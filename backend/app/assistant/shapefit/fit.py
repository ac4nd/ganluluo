"""形状拟合引擎：把目标轮廓贴合到起点附近的路网上（纯函数、确定性）。

算法（对每个候选放置：缩放 × 旋转）：
轮廓归一化 → 放置到起点附近 → DP 简化 + 加密为锚点 → 锚点吸附路网（死路
惩罚）→ viability 门（吸附率/平均距离不达标的放置不寻路）→ 相邻锚点间带
“偏离锚点多边形惩罚”的最短路成环（失败时减锚点重试一次，仍失败用直线
connector 并诚实告警）→ 起点接驳段 → 相似度（÷0.25R，从严）打分 →
质量门（相似度/直线连接占比/绕行）→ 取最优。路网不在起点旁时（center 模式）
按 8 方向平移回退并如实告警。
段 kind 诚实区分 road/track/access/connector；攀爬边（SAC T4+/via ferrata）
优先绕开、无法绕开时段级标注。同输入逐字段同输出。
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from app.assistant.shapefit.graph import CLIMB_SAC_SCALE, LocalFrame, NetworkGraph, Snap, haversine_m
from app.assistant.shapefit.router import Path, route
from app.assistant.shapefit.similarity import (
    chamfer,
    point_to_polyline_dist,
    resample_closed,
    similarity_from_chamfer,
)
from app.assistant.shapes import build_shape, densify_closed, normalize_closed, simplify_closed

# 拟合评估中环折线与轮廓的重采样步长（米）：本地米制下的几何比较粒度
_CHAMFER_STEP_M = 25.0


@dataclass(frozen=True, slots=True)
class FitConfig:
    """拟合参数：旋转/缩放搜索、锚点密度、吸附与 viability/质量门、平移回退。"""

    rotations: int = 12
    scales: tuple[float, ...] = (1.0, 0.8, 1.33)  # 请求尺寸上下各一档；请求尺寸由打分偏好保护
    top_k: int = 4
    snap_ratio: float = 0.35
    simplify_ratio: float = 0.04
    outline_penalty: float = 2.0  # 偏离轮廓惩罚（×d/R）：越大越贴轮廓、越长
    max_anchor_spacing_ratio: float = 0.35  # DP 锚点加密：相邻锚点 ≤ 0.35R
    stub_penalty_ratio: float = 0.3  # 锚点吸附时死路边的附加距离（×R）
    similarity_scale_ratio: float = 0.25  # 相似度分母 = 0.25R（越小编越严）
    max_miss_ratio: float = 0.1  # viability：未吸附锚点占比上限
    max_mean_snap_ratio: float = 0.15  # viability：平均吸附距离 / R 上限
    shift_ratio: float = 1.25  # 平移回退：8 方向 × 1.25R
    min_similarity: float = 0.6  # 质量门
    max_connector_ratio: float = 0.15
    max_detour: float = 2.2
    fit_tolerance_ratio: float = 0.15  # 贴合率容差 = 0.15R
    min_fit_ratio: float = 0.8  # 质量门：轮廓至少 80% 被走到
    max_routed: int = 10  # 质量门全灭时的懒扫描预算（寻路候选数上限）
    size_preference: float = 0.3  # 偏离请求尺寸的扣分系数（× |1 − scale|）


@dataclass(frozen=True, slots=True)
class FitSegment:
    """拟合路线的一段：kind=road（地图路网）/ track（库内轨迹）/ access（起点接驳）/
    connector（无法沿路网连通的直线连接，不可通行）。climb/labels/climb_notes 取途经边。"""

    kind: str
    points: tuple[tuple[float, float], ...]  # (lat, lon)
    km: float
    climb: bool
    labels: tuple[str, ...]
    climb_notes: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "points": [list(p) for p in self.points],
            "km": self.km,
            "climb": self.climb,
            "labels": list(self.labels),
            "climb_notes": list(self.climb_notes),
        }


@dataclass(frozen=True, slots=True)
class ShapeFit:
    """拟合结果：分段路线 + 指标 + 诚实告警。outline/center/bounds 为 (lat, lon)。"""

    shape: str
    radius_m: float  # 实际放置半径（= scale × 请求半径）
    rotation_deg: float
    start_mode: str
    segments: tuple[FitSegment, ...]
    outline: tuple[tuple[float, float], ...]  # 放置后的目标轮廓（展示用虚线）
    start: tuple[float, float]
    loop_km: float
    access_km: float
    total_km: float
    similarity: float
    fit_ratio: float  # 贴合率：轮廓采样点中被走到（≤容差）的比例
    detour_ratio: float
    connector_km: float
    anchors_total: int
    anchors_dropped: int
    has_climb: bool
    climb_segments: int
    warnings: tuple[str, ...]
    center: tuple[float, float]  # 放置中心（平移回退时 ≠ start）
    bounds: tuple[float, float, float, float]  # (min_lat, min_lon, max_lat, max_lon) 寻路范围

    def to_dict(self) -> dict[str, object]:
        return {
            "shape": self.shape,
            "radius_m": self.radius_m,
            "rotation_deg": self.rotation_deg,
            "start_mode": self.start_mode,
            "segments": [s.to_dict() for s in self.segments],
            "outline": [list(p) for p in self.outline],
            "start": list(self.start),
            "loop_km": self.loop_km,
            "access_km": self.access_km,
            "total_km": self.total_km,
            "similarity": self.similarity,
            "fit_ratio": self.fit_ratio,
            "detour_ratio": self.detour_ratio,
            "connector_km": self.connector_km,
            "anchors_total": self.anchors_total,
            "anchors_dropped": self.anchors_dropped,
            "has_climb": self.has_climb,
            "climb_segments": self.climb_segments,
            "warnings": list(self.warnings),
            "center": list(self.center),
            "bounds": list(self.bounds),
        }


class ShapeFitError(RuntimeError):
    """拟合失败：code ∈ {"EMPTY_NETWORK", "NO_NETWORK_NEAR_START", "FIT_FAILED",
    "LOW_QUALITY"}。FIT_FAILED 表示该位置不可行（大片无路网）；LOW_QUALITY
    表示路网可行但无法贴合出达标形状（相似度/贴合率/直线连接占比/绕行之一
    不达标）；低于质量门的结果绝不返回。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# ---------- 候选放置 ----------

_SHIFT_DIRECTIONS = 8  # 平移回退的方向数


@dataclass(frozen=True, slots=True)
class _Candidate:
    """一个候选放置：缩放/旋转下标、旋转角、放置半径与轮廓点列（本地米制）。"""

    scale_idx: int
    rotation_idx: int
    rotation_deg: float
    radius_m: float
    scale: float
    outline_xy: tuple[tuple[float, float], ...]
    center_xy: tuple[float, float]
    shift_distance: float = 0.0  # 相对起点的平移量（0 = 未平移）


def _place(
    norm: Sequence[tuple[float, float]],
    scale_idx: int,
    rotation_idx: int,
    cfg: FitConfig,
    radius_m: float,
    *,
    edge_mode: bool,
    shift_idx: int = -1,
) -> _Candidate:
    """P = c + Rot(θ)(R × norm)；center 模式 c=(0,0)（可平移），edge 模式首点落在
    本地原点且不平移。平移量 = shift_ratio × R，方向为 8 均布方向之一。"""
    theta_deg = 360.0 * rotation_idx / cfg.rotations
    theta = math.radians(theta_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    scale = cfg.scales[scale_idx]
    r = scale * radius_m
    rotated = [((x * r) * cos_t - (y * r) * sin_t, (x * r) * sin_t + (y * r) * cos_t) for x, y in norm]
    shift_distance = 0.0
    if edge_mode:
        fx, fy = rotated[0]
        center = (-fx, -fy)
        outline = tuple((x + center[0], y + center[1]) for x, y in rotated)
    else:
        center = (0.0, 0.0)
        if shift_idx >= 0:
            shift_distance = cfg.shift_ratio * r
            ang = 2.0 * math.pi * shift_idx / _SHIFT_DIRECTIONS
            center = (math.cos(ang) * shift_distance, math.sin(ang) * shift_distance)
        outline = tuple((x + center[0], y + center[1]) for x, y in rotated)
    return _Candidate(scale_idx, rotation_idx, theta_deg, r, scale, outline, center, shift_distance)


def _prescore(snaps: list[Snap | None], anchor_count: int, reach: float, radius_m: float) -> float:
    """预分（越小越好）：平均吸附距离（未吸附取上限 reach）/R + 未吸附比例。"""
    total = 0.0
    missed = 0
    for s in snaps:
        if s is None:
            total += reach
            missed += 1
        else:
            total += min(s.dist, reach)
    return total / (anchor_count * radius_m) + 1.0 * missed / anchor_count


def _snap_anchors(
    frame: LocalFrame, anchors: Sequence[tuple[float, float]], reach: float, stub_penalty: float
) -> list[Snap | None]:
    """锚点逐点吸附；stub_penalty 使死路边按 dist + 惩罚参与比较（返回真实距离）。"""
    return [frame.snap(ax, ay, reach, stub_penalty=stub_penalty) for ax, ay in anchors]


def _viable(snaps: list[Snap | None], reach: float, radius_m: float, cfg: FitConfig) -> bool:
    """可行性门：未吸附锚点占比 ≤ max_miss_ratio 且平均吸附距离（未吸附取上限）
    ≤ max_mean_snap_ratio × R。不达标的放置直接不参与寻路——宁可不返回，
    也不沿水边拼出垃圾环。"""
    n = len(snaps)
    if n == 0:
        return False
    total = 0.0
    missed = 0
    for s in snaps:
        if s is None:
            total += reach
            missed += 1
        else:
            total += min(s.dist, reach)
    if missed / n > cfg.max_miss_ratio:
        return False
    return total / (n * radius_m) <= cfg.max_mean_snap_ratio


# 相邻锚点间 / 起点接驳路径的几何长度相对直线距离的上限。
# 接受与否只看几何长度：代价 = 长度 × 道路等级 × (1 + 偏离轮廓惩罚)，惩罚一大"代价上限"
# 就会误杀正常的弯曲步道（公园实测：20 段衔接里 5 段被代价上限误杀），代价只用于选路。
_MAX_GAP_WANDER_RATIO = 3.5
_MAX_ACCESS_WANDER_RATIO = 3.0
_MIN_STRAIGHT_M = 30.0  # 两吸附点几乎重合时的长度下限，避免 0 × 比例把零长路径也剪掉
_LENGTH_PRUNE_SLACK = 1.5  # 寻路器长度剪枝留余量：代价最优路径未必是长度最短路径


def _route_gap(
    frame: LocalFrame,
    a: Snap,
    b: Snap,
    *,
    penalty: dict[int, float],
    bounds: tuple[float, float, float, float] | None,
) -> Path | None:
    """相邻锚点间寻路：几何长度 ≤ 3.5 × 直距，否则 None（代价只决定走哪条路）。"""
    straight = math.dist((a.x, a.y), (b.x, b.y))
    limit = _MAX_GAP_WANDER_RATIO * max(straight, _MIN_STRAIGHT_M)
    path = route(frame, a, b, max_cost=math.inf, penalty=penalty, bounds=bounds,
                 max_length_m=_LENGTH_PRUNE_SLACK * limit)
    if path is not None and path.length_m > limit:
        return None
    return path


def _route_access(frame: LocalFrame, a: Snap, b: Snap) -> Path | None:
    """起点接驳寻路：几何长度 ≤ 3 × 直距，否则 None。"""
    straight = math.dist((a.x, a.y), (b.x, b.y))
    limit = _MAX_ACCESS_WANDER_RATIO * max(straight, _MIN_STRAIGHT_M)
    path = route(frame, a, b, max_cost=math.inf, max_length_m=_LENGTH_PRUNE_SLACK * limit)
    if path is not None and path.length_m > limit:
        return None
    return path


def _fit_ratio(
    outline_pts: Sequence[tuple[float, float]],
    walked_pts: Sequence[tuple[float, float]],
    tolerance_m: float,
) -> float:
    """贴合率：outline_pts 中到 walked_pts 折线距离 ≤ tolerance 的比例。

    与平均相似度互补——平均会掩盖“整条边没画到”，贴合率反映轮廓有多大
    比例真的被走到了。walked_pts 不足两点（没有可行走折线）时为 0.0。
    """
    if not outline_pts or len(walked_pts) < 2:
        return 0.0
    reached = sum(
        1 for p in outline_pts
        if point_to_polyline_dist(p, walked_pts, closed=True) <= tolerance_m
    )
    return reached / len(outline_pts)


def _score(
    *,
    similarity: float,
    detour_ratio: float,
    connector_ratio: float,
    dropped_ratio: float,
    scale: float,
    fit_ratio: float,
    shift_distance: float,
    radius_m: float,
    size_preference: float = 0.3,
) -> float:
    """候选放置的打分：相似度为主，绕行/直线连接/丢锚点/尺寸偏移/平移/未贴合逐步扣分。"""
    return (similarity
            - 0.5 * max(0.0, detour_ratio - 1.3)
            - 0.6 * connector_ratio
            - 0.05 * dropped_ratio
            - size_preference * abs(1.0 - scale)  # 请求尺寸优先：质量相近时不多不少才最好
            - 0.05 * (shift_distance / radius_m if radius_m > 0 else 0.0)
            - 0.5 * (1.0 - fit_ratio))


def _choose_entry(
    frame: LocalFrame,
    start_snap: Snap,
    ring: list[int],
    snaps: list[Snap | None],
) -> tuple[int, Path | None]:
    """center 模式的入口锚点：按直距取最近 4 个保留锚点逐一试接驳路由
    （代价与几何长度双上限），取路由长度最小者（平局取直距小者、再取环序
    靠前者）；全都不通则回退直距最近者，交给既有接驳逻辑决定。"""
    def straight_key(k: int) -> tuple[float, int]:
        s = snaps[ring[k]]
        assert s is not None  # ring 只含已吸附的锚点
        return math.hypot(s.x, s.y), k

    ranked = sorted(range(len(ring)), key=straight_key)[:4]
    best: tuple[tuple[float, float, int], int, Path] | None = None
    for k in ranked:
        s = snaps[ring[k]]
        assert s is not None
        path = _route_access(frame, start_snap, s)
        if path is None:
            continue
        key = (path.length_m, math.hypot(s.x, s.y), k)
        if best is None or key < best[0]:
            best = (key, k, path)
    if best is not None:
        return best[1], best[2]
    return ranked[0], None


# ---------- 环构建 ----------


@dataclass(frozen=True, slots=True)
class _GapRoute:
    """相邻锚点间的衔接：沿路网路径，或 path=None 表示直线 connector（不可通行）。"""

    path: Path | None
    a_snap: Snap
    b_snap: Snap


def _same_point(a: Snap, b: Snap) -> bool:
    return a.edge == b.edge and a.t == b.t


def _build_loop(
    frame: LocalFrame,
    ring: list[int],  # 保留锚点的原始下标（轮廓顺序，均有吸附）
    snaps: list[Snap | None],
    penalty: dict[int, float],
    bounds: tuple[float, float, float, float],
    protect_first: bool,
) -> tuple[list[int], list[_GapRoute | None], int]:
    """按轮廓顺序连接相邻保留锚点成环。

    返回 (最终 ring, outcomes, dropped)：outcomes[k] 为 ring[k]→ring[(k+1)%n] 的
    衔接（_GapRoute 或 None=同一吸附点跳过）。**丢锚点优先**：单个衔接失败时
    去掉吸附距离较大的一端（protect_first 时的首锚点不可去——它是失败 gap
    的端点时丢另一端，平局丢后出现者），把两侧邻接合并后重试，如此反复，
    只要环还能保住 > 3 个锚点；直线 connector 只在环已缩到 3 个锚点（或两端
    都受保护）仍失败时作为最后手段。
    """
    order = list(ring)
    outcomes: list[_GapRoute | None] = []
    dropped = 0

    def make(a_id: int, b_id: int) -> _GapRoute | None:
        sa, sb = snaps[a_id], snaps[b_id]
        assert sa is not None and sb is not None
        if _same_point(sa, sb):
            return None  # 同一吸附点：跳过
        return _GapRoute(_route_gap(frame, sa, sb, penalty=penalty, bounds=bounds), sa, sb)

    def victim_of(a_id: int, b_id: int, a_pos: int) -> int:
        """丢吸附距离较大的一端；受保护的首锚点不可丢（丢另一端），平局丢后出现者。"""
        a_prot = protect_first and a_id == 0
        b_prot = protect_first and b_id == 0
        sa, sb = snaps[a_id], snaps[b_id]
        assert sa is not None and sb is not None
        if a_prot:
            return a_pos + 1
        if b_prot:
            return a_pos
        return a_pos + 1 if sb.dist > sa.dist else a_pos

    # 线性 gap：order[k] → order[k+1]，k = 0..n-2
    pos = 0
    while pos < len(order) - 1:
        outcome = make(order[pos], order[pos + 1])
        failed = outcome is not None and outcome.path is None
        a_id, b_id = order[pos], order[pos + 1]
        a_prot = protect_first and a_id == 0
        b_prot = protect_first and b_id == 0
        if failed and len(order) > 3 and not (a_prot and b_prot):
            victim = victim_of(a_id, b_id, pos)
            dropped += 1
            del order[victim]
            if victim == pos:
                # 合并 gap 为 (order[pos-1] → 原 order[pos+1])：丢弃前一个 outcome 并回退
                if outcomes:
                    outcomes.pop()
                pos = max(pos - 1, 0)
            # victim == pos+1：合并 gap 就是当前位置 (pos → 新的 pos+1)，原地重试
            continue
        outcomes.append(outcome)  # route / skip / 环缩到 3 时最后手段的 connector
        pos += 1

    # 闭合 gap：order[-1] → order[0]
    while True:
        outcome = make(order[-1], order[0])
        failed = outcome is not None and outcome.path is None
        a_id, b_id = order[-1], order[0]
        a_prot = protect_first and a_id == 0
        b_prot = protect_first and b_id == 0
        if failed and len(order) > 3 and not (a_prot and b_prot):
            victim = victim_of(a_id, b_id, len(order) - 1)
            dropped += 1
            if victim == len(order) - 1:
                # 丢末锚点：以它为端点的前一个线性 outcome 已失效
                del order[-1]
                if outcomes:
                    outcomes.pop()
            else:
                # 丢首锚点：第一个线性 outcome (old[0]→old[1]) 已失效
                del order[0]
                if outcomes:
                    del outcomes[0]
            continue  # 重新处理新的闭合 gap
        outcomes.append(outcome)  # route / skip / 最后手段的 connector
        break
    return order, outcomes, dropped


# ---------- 段构建与指标 ----------


def _segment_from_path(frame: LocalFrame, path: Path, kind: str | None = None) -> FitSegment:
    pts = tuple(frame.to_latlon(x, y) for x, y in path.points)
    km = sum(haversine_m(a[0], a[1], b[0], b[1]) for a, b in pairwise(pts)) / 1000.0
    edges = [frame.graph.edges[i] for i in path.edges]
    climb = any(e.climb for e in edges)
    notes: list[str] = []
    for e in edges:
        if e.sac_scale in CLIMB_SAC_SCALE:
            note = f"SAC {e.sac_scale}"
            if note not in notes:
                notes.append(note)
        if (e.via_ferrata or e.highway == "via_ferrata") and "via ferrata" not in notes:
            notes.append("via ferrata")
    labels: list[str] = []
    for e in edges:
        label = e.name or e.highway
        if label and label not in labels:
            labels.append(label)
    seg_kind = kind if kind is not None else ("track" if edges and all(e.source == "track" for e in edges) else "road")
    return FitSegment(seg_kind, pts, km, climb, tuple(labels[:6]), tuple(notes))


def _connector_segment(frame: LocalFrame, a: Snap, b: Snap) -> FitSegment:
    pa = frame.to_latlon(a.x, a.y)
    pb = frame.to_latlon(b.x, b.y)
    km = haversine_m(pa[0], pa[1], pb[0], pb[1]) / 1000.0
    return FitSegment("connector", (pa, pb), km, False, (), ())


def _closed_perimeter(pts: Sequence[tuple[float, float]]) -> float:
    n = len(pts)
    return sum(math.dist(pts[i], pts[(i + 1) % n]) for i in range(n))


def _evaluate_candidate(
    frame: LocalFrame,
    cand: _Candidate,
    anchors: list[tuple[float, float]],
    snaps: list[Snap | None],
    start_snap: Snap,
    cfg: FitConfig,
    start_mode: str,
    shape: str,
    start: tuple[float, float],
) -> tuple[float, ShapeFit] | None:
    """构建一个候选的完整环 + 接驳并打分；无法成环返回 None。

    anchors 为加密后的锚点（环按它走，惩罚多边形也用它——比 256 点轮廓稀疏
    一个量级，语义相同）。
    """
    ring = [i for i, s in enumerate(snaps) if s is not None]
    if len(ring) < 3:
        return None
    radius = cand.radius_m
    xs = [p[0] for p in cand.outline_xy]
    ys = [p[1] for p in cand.outline_xy]
    bounds = (min(xs) - radius, min(ys) - radius, max(xs) + radius, max(ys) + radius)
    # 偏离轮廓惩罚：边中点到锚点多边形（闭环）的距离 / R（只算界内会被展开的边）
    penalty: dict[int, float] = {}
    for eidx in range(len(frame.graph.edges)):
        mx, my = frame.point_on_edge(eidx, 0.5)
        if bounds[0] <= mx <= bounds[2] and bounds[1] <= my <= bounds[3]:
            penalty[eidx] = cfg.outline_penalty * point_to_polyline_dist(
                (mx, my), anchors, closed=True) / radius
    final_ring, outcomes, dropped = _build_loop(
        frame, ring, snaps, penalty, bounds, protect_first=(start_mode == "edge"))
    # 入口锚点：edge 模式固定为首锚点；center 模式按接驳路由长度挑（直距近的
    # 锚点可能要绕大片无路区，直距只用来排序候选）
    access_probe: Path | None = None
    if start_mode == "edge":
        entry = final_ring.index(0) if 0 in final_ring else 0
    else:
        entry, access_probe = _choose_entry(frame, start_snap, final_ring, snaps)
    ordered_ring = final_ring[entry:] + final_ring[:entry]
    ordered_outcomes = outcomes[entry:] + outcomes[:entry]
    # 环折线（本地米制）与环段；walked_xy 只含真正沿路网走过的部分（不含 connector）
    entry_snap = snaps[ordered_ring[0]]
    assert entry_snap is not None
    loop_xy: list[tuple[float, float]] = [(entry_snap.x, entry_snap.y)]
    walked_xy: list[tuple[float, float]] = [(entry_snap.x, entry_snap.y)]
    loop_segments: list[FitSegment] = []
    loop_len = 0.0
    connector_len = 0.0
    connector_gaps = 0
    for k, oc in enumerate(ordered_outcomes):
        if oc is None:
            continue  # 同一吸附点
        if oc.path is not None and not oc.path.edges and oc.path.length_m == 0.0:
            continue  # 零长度空路径（相邻锚点吸附到同一节点）：不产段
        if oc.path is None:
            loop_segments.append(_connector_segment(frame, oc.a_snap, oc.b_snap))
            loop_xy.append((oc.b_snap.x, oc.b_snap.y))
            connector_len += math.dist((oc.a_snap.x, oc.a_snap.y), (oc.b_snap.x, oc.b_snap.y))
            connector_gaps += 1
        else:
            loop_segments.append(_segment_from_path(frame, oc.path))
            loop_xy.extend(oc.path.points[1:])
            walked_xy.extend(oc.path.points[1:])
            loop_len += sum(math.dist(p, q) for p, q in pairwise(oc.path.points))
    loop_len += connector_len
    if len(loop_xy) < 3 or loop_len <= 0.0:
        return None
    # 起点接驳：与入口吸附点不同点时沿路网往返，失败则直线连接。
    # center 模式的入口选择阶段已经路由过一次（access_probe），直接复用。
    access_segments: list[FitSegment] = []
    access_km = 0.0
    access_connector = False
    if not _same_point(start_snap, entry_snap):
        access_path = access_probe
        if access_path is None:
            access_path = _route_access(frame, start_snap, entry_snap)
        if access_path is not None:
            seg = _segment_from_path(frame, access_path, kind="access")
            back = tuple(reversed(seg.points[:-1]))
            pts = tuple(seg.points) + back
            km = seg.km * 2.0
            access_segments.append(FitSegment("access", pts, km, seg.climb, seg.labels, seg.climb_notes))
            access_km = km
        else:
            access_segments.append(_connector_segment(frame, start_snap, entry_snap))
            access_km = access_segments[-1].km
            connector_len += math.dist((start_snap.x, start_snap.y), (entry_snap.x, entry_snap.y))
            access_connector = True
    # 指标与打分
    outline_rs = resample_closed(list(cand.outline_xy), _CHAMFER_STEP_M)
    cham = chamfer(resample_closed(loop_xy, _CHAMFER_STEP_M), outline_rs)
    similarity = similarity_from_chamfer(cham, radius, cfg.similarity_scale_ratio)
    # 贴合率：轮廓采样点被真正走到（≤ 0.15R）的比例；只数沿路网的折线，
    # 直线连接不算“走到”（平均相似度会掩盖整条边没画到）
    fit_ratio = _fit_ratio(outline_rs, walked_xy, cfg.fit_tolerance_ratio * radius)
    perimeter = _closed_perimeter(cand.outline_xy)
    detour = loop_len / perimeter if perimeter > 0 else math.inf
    connector_ratio = connector_len / loop_len
    anchors_total = len(anchors)
    score = _score(similarity=similarity, detour_ratio=detour, connector_ratio=connector_ratio,
                   dropped_ratio=dropped / anchors_total, scale=cand.scale, fit_ratio=fit_ratio,
                   shift_distance=cand.shift_distance, radius_m=radius,
                   size_preference=cfg.size_preference)
    warnings_list: list[str] = []
    if cand.shift_distance > 0.0:
        warnings_list.append(
            f"所选位置附近路网不足，形状已平移到起点附近约 {round(cand.shift_distance)} m 处")
    if dropped > 0:
        warnings_list.append(f"{dropped} 个轮廓点附近没有可通行道路，路线在这些位置偏离了目标形状")
    if connector_gaps > 0:
        warnings_list.append(f"{connector_gaps} 处无法沿路网连通，已用直线连接（不可直接通行）")
    if access_connector:
        warnings_list.append("起点接驳无法沿路网连通，已用直线连接（不可直接通行）")
    if detour > 1.6:
        warnings_list.append("路网较稀疏，绕行较多，实际路线可能与目标形状有偏差")
    segments = tuple(access_segments + loop_segments)
    loop_km = sum(s.km for s in loop_segments)
    connector_km = sum(s.km for s in segments if s.kind == "connector")
    corners = [
        frame.to_latlon(bounds[0], bounds[1]), frame.to_latlon(bounds[2], bounds[1]),
        frame.to_latlon(bounds[2], bounds[3]), frame.to_latlon(bounds[0], bounds[3]),
    ]
    latlon_bounds = (
        min(c[0] for c in corners), min(c[1] for c in corners),
        max(c[0] for c in corners), max(c[1] for c in corners),
    )
    fit = ShapeFit(
        shape=shape,
        radius_m=radius,
        rotation_deg=cand.rotation_deg,
        start_mode=start_mode,
        segments=segments,
        outline=tuple(frame.to_latlon(x, y) for x, y in cand.outline_xy),
        start=(float(start[0]), float(start[1])),
        loop_km=loop_km,
        access_km=access_km,
        total_km=loop_km + access_km,
        similarity=similarity,
        fit_ratio=fit_ratio,
        detour_ratio=detour,
        connector_km=connector_km,
        anchors_total=anchors_total,
        anchors_dropped=dropped,
        has_climb=any(s.climb for s in segments),
        climb_segments=sum(1 for s in segments if s.climb),
        warnings=tuple(warnings_list),
        center=frame.to_latlon(*cand.center_xy),
        bounds=latlon_bounds,
    )
    return score, fit


def _select_best(
    viable: list,
    accept: Callable[[Any], tuple[float, ShapeFit] | None],
    top_k: int,
    max_routed: int,
) -> tuple[tuple[float, ShapeFit] | None, int]:
    """按预分序扫描候选，返回 (最优达标结果, 实际路由的候选数)（确定性）。

    预分前 top_k 内取已路由者中分数最高者；top_k 全灭时按序继续懒扫描，
    找到首个达标者即停。全程最多寻路 max_routed 个候选（预算保护）。
    """
    best: tuple[float, ShapeFit] | None = None
    routed = 0
    for idx, item in enumerate(viable):
        if idx >= top_k and best is not None:
            break  # 预分前 top_k 内已有达标者；懒扫描只在全灭时进行
        if routed >= max_routed:
            break  # 懒扫描预算
        routed += 1
        result = accept(item)
        if result is not None and (best is None or result[0] > best[0]):
            best = result
    return best, routed


def fit_shape(
    outline: Sequence[tuple[float, float]],
    graph: NetworkGraph,
    start: tuple[float, float],
    *,
    radius_m: float = 600.0,
    start_mode: str = "center",
    shape: str = "custom",
    config: FitConfig = FitConfig(),
) -> ShapeFit:
    """把闭合轮廓 outline 贴合到 graph 上、以 start（lat, lon）为起点的形状轨迹。

    start_mode="center"：轮廓中心放在起点（路网不在起点旁时可平移到附近路网，
    并如实告警）；"edge"：轮廓首点落在起点（不平移）。
    空图 → ShapeFitError("EMPTY_NETWORK")；起点附近（0.5R，放宽至 1.0R）无路网
    → ShapeFitError("NO_NETWORK_NEAR_START")；所有放置（含平移回退）都不可行
    → ShapeFitError("FIT_FAILED")；有可行放置但质量不达标（相似度/直线连接
    占比/绕行）→ ShapeFitError("LOW_QUALITY")——绝不悄悄返回劣质结果。
    ShapeFit.radius_m 报告实际放置半径（= scale × 请求半径，默认 600 m；在请求尺寸的
    0.8×–1.33× 间搜索并偏好请求尺寸——路网太粗时略放大比画不出形状更好）。
    """
    if start_mode not in ("center", "edge"):
        raise ValueError("start_mode 必须为 center 或 edge")
    if not graph.edges:
        raise ShapeFitError("EMPTY_NETWORK", "路网为空，无法拟合形状轨迹")
    max_scale = max(config.scales)
    frame = LocalFrame(graph, start[0], start[1])
    start_snap = frame.snap(0.0, 0.0, 0.5 * radius_m * max_scale) \
        or frame.snap(0.0, 0.0, radius_m * max_scale)
    if start_snap is None:
        raise ShapeFitError("NO_NETWORK_NEAR_START", "起点附近没有可用的路网")
    norm, _, _ = normalize_closed(outline)
    edge_mode = start_mode == "edge"

    def entry_for(cand: _Candidate) -> tuple:
        """放置 → DP 简化 + 加密锚点 + 吸附（含死路惩罚）+ 预分。"""
        simplified = simplify_closed(list(cand.outline_xy), config.simplify_ratio * cand.radius_m)
        anchors = densify_closed(simplified, config.max_anchor_spacing_ratio * cand.radius_m)
        reach = config.snap_ratio * cand.radius_m
        snaps = _snap_anchors(frame, anchors, reach, config.stub_penalty_ratio * cand.radius_m)
        key = (_prescore(snaps, len(anchors), reach, cand.radius_m),
               cand.scale_idx, cand.rotation_idx, cand.shift_distance)
        return (key, cand, anchors, snaps)

    pool = [entry_for(_place(norm, ci, ri, config, radius_m, edge_mode=edge_mode))
            for ci in range(len(config.scales)) for ri in range(config.rotations)]
    viable = [item for item in pool if _viable(item[3], config.snap_ratio * item[1].radius_m,
                                               item[1].radius_m, config)]
    if not viable and not edge_mode:
        # 平移回退：8 方向 × 全部缩放/旋转，把轮廓中心挪到起点附近的路网上
        pool = [entry_for(_place(norm, ci, ri, config, radius_m, edge_mode=False, shift_idx=si))
                for si in range(_SHIFT_DIRECTIONS)
                for ci in range(len(config.scales))
                for ri in range(config.rotations)]
        viable = [item for item in pool if _viable(item[3], config.snap_ratio * item[1].radius_m,
                                                   item[1].radius_m, config)]
    if not viable:
        raise ShapeFitError(
            "FIT_FAILED",
            "所选位置附近大片区域没有可通行的路网（可能是水域、山体或路网数据缺失），请换个位置或缩小范围再试")
    viable.sort(key=lambda item: item[0])

    def accept(item: tuple) -> tuple[float, ShapeFit] | None:
        _key, cand, anchors, snaps = item
        result = _evaluate_candidate(frame, cand, anchors, snaps, start_snap, config,
                                     start_mode, shape, start)
        if result is None:
            return None
        score, fit = result
        connector_ratio = fit.connector_km / fit.loop_km if fit.loop_km > 0 else math.inf
        # 质量门：不达标的结果不能成为答案
        if (fit.similarity < config.min_similarity
                or connector_ratio > config.max_connector_ratio
                or fit.detour_ratio > config.max_detour
                or fit.fit_ratio < config.min_fit_ratio):
            return None
        return score, fit

    best = _select_best(viable, accept, config.top_k, config.max_routed)[0]
    if best is None:
        raise ShapeFitError("LOW_QUALITY", "附近路网太稀疏，无法贴合这个形状，建议缩小范围或换个位置")
    return best[1]


def fit_shape_by_name(
    name: str,
    graph: NetworkGraph,
    start: tuple[float, float],
    *,
    radius_m: float = 600.0,
    start_mode: str = "center",
    config: FitConfig = FitConfig(),
) -> ShapeFit:
    """按形状名取轮廓并拟合（fit_shape 的便利封装）。未知形状抛 ValueError。"""
    return fit_shape(build_shape(name), graph, start, radius_m=radius_m,
                     start_mode=start_mode, shape=name, config=config)
