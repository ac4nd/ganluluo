"""轨迹/轮廓相似度：重采样、点-折线距离、chamfer 与旋转不变的形状打分。

纯函数、无 IO、确定性。库内轨迹与目标轮廓都经 normalize_closed 归一化
（质心在原点、最大半径 1），因此尺度/平移天然无关；旋转通过在固定角度
网格上搜索取最优消除。归一化半径为 1，故 chamfer 的单位即归一半径，
相似度 = clamp(1 − chamfer, 0, 1)。
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import pairwise

from app.assistant.shapes import normalize_closed


def _strip_closing(points: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
    pts = [(float(p[0]), float(p[1])) for p in points]
    if len(pts) >= 2 and pts[-1] == pts[0]:
        return pts[:-1]
    return pts


def _closed_perimeter(pts: list[tuple[float, float]]) -> tuple[float, list[float]]:
    """闭合折线周长（含末点→首点闭合段）与逐段长度表。"""
    n = len(pts)
    seglen = [math.dist(pts[i], pts[(i + 1) % n]) for i in range(n)]
    return sum(seglen), seglen


def _walk_samples(
    pts: list[tuple[float, float]], targets: list[float]
) -> list[tuple[float, float]]:
    """沿闭合折线按给定累计弧长位置采样（targets 单调递增，O(n+m) 单遍扫描）。"""
    n = len(pts)
    seglen = _closed_perimeter(pts)[1]
    out: list[tuple[float, float]] = []
    seg_i, seg_acc = 0, 0.0
    for target in targets:
        while seg_acc + seglen[seg_i] < target:
            seg_acc += seglen[seg_i]
            seg_i = (seg_i + 1) % n
        seg = seglen[seg_i]
        t = (target - seg_acc) / seg if seg > 0 else 0.0
        ax, ay = pts[seg_i]
        bx, by = pts[(seg_i + 1) % n]
        out.append((ax + t * (bx - ax), ay + t * (by - ay)))
    return out


def resample_closed(points: Sequence[Sequence[float]], step_m: float) -> list[tuple[float, float]]:
    """闭合折线等弧长重采样：间距约 step_m（周长/step 四舍五入，至少 3 点）。

    输入可含/不含闭合重复点；输出不含闭合重复点。step_m ≤ 0 或周长为 0 →
    ValueError。
    """
    if step_m <= 0:
        raise ValueError("step_m 必须为正")
    pts = _strip_closing(points)
    total, _ = _closed_perimeter(pts)
    if total == 0.0:
        raise ValueError("闭合折线周长为 0")
    n = max(3, round(total / step_m))
    return _walk_samples(pts, [total * k / n for k in range(n)])


def resample_open(points: Sequence[Sequence[float]], step_m: float) -> list[tuple[float, float]]:
    """开放折线等弧长重采样：段数 = round(周长/step)（至少 1），含首末点。"""
    if step_m <= 0:
        raise ValueError("step_m 必须为正")
    pts = [(float(p[0]), float(p[1])) for p in points]
    if len(pts) < 2:
        return list(pts)
    seglen = [math.dist(a, b) for a, b in pairwise(pts)]
    total = sum(seglen)
    if total == 0.0:
        raise ValueError("折线长度为 0")
    m = max(1, round(total / step_m))
    out: list[tuple[float, float]] = []
    seg_i, acc = 0, 0.0
    for k in range(m + 1):
        target = total * k / m
        while seg_i < len(seglen) - 1 and acc + seglen[seg_i] < target:
            acc += seglen[seg_i]
            seg_i += 1
        seg = seglen[seg_i]
        t = (target - acc) / seg if seg > 0 else 0.0
        ax, ay = pts[seg_i]
        bx, by = pts[seg_i + 1]
        out.append((ax + t * (bx - ax), ay + t * (by - ay)))
    return out


def point_to_polyline_dist(
    p: tuple[float, float], poly: Sequence[tuple[float, float]], closed: bool
) -> float:
    """点 p 到折线（逐段线段）的最近距离；closed=True 时含末点→首点闭合段。

    先用顶点距离得到上界，再扫描线段：包围盒距离不小于当前上界的线段直接
    跳过（不影响精确结果，纯性能优化）。
    """
    px, py = float(p[0]), float(p[1])
    n = len(poly)
    if n == 0:
        raise ValueError("折线为空")
    # 第一遍：顶点距离 → 上界（无除法，便宜）
    best2 = float("inf")
    for q in poly:
        ex, ey = px - q[0], py - q[1]
        best2 = min(best2, ex * ex + ey * ey)
    # 第二遍：逐线段精确化（包围盒快速排除）
    last = n if closed else n - 1  # 闭合时最后一段连回首点
    for i in range(last):
        ax, ay = poly[i][0], poly[i][1]
        bx, by = poly[(i + 1) % n][0], poly[(i + 1) % n][1]
        if px < ax and px < bx:
            ex = min(ax, bx) - px
        elif px > ax and px > bx:
            ex = px - max(ax, bx)
        else:
            ex = 0.0
        if py < ay and py < by:
            ey = min(ay, by) - py
        elif py > ay and py > by:
            ey = py - max(ay, by)
        else:
            ey = 0.0
        if ex * ex + ey * ey >= best2:
            continue
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy
        if l2 <= 0.0:
            qx, qy = ax, ay
        else:
            t = min(max(((px - ax) * dx + (py - ay) * dy) / l2, 0.0), 1.0)
            qx, qy = ax + t * dx, ay + t * dy
        ex, ey = px - qx, py - qy
        best2 = min(best2, ex * ex + ey * ey)
    return math.sqrt(best2)


def chamfer(a: Sequence[tuple[float, float]], b: Sequence[tuple[float, float]]) -> float:
    """两条闭合折线的对称平均最近距离：a→b 与 b→a 最近距离均值的一半。"""
    if not a or not b:
        raise ValueError("折线为空")
    b_pts = [(float(p[0]), float(p[1])) for p in b]
    a_pts = [(float(p[0]), float(p[1])) for p in a]
    d_ab = sum(point_to_polyline_dist(p, b_pts, closed=True) for p in a_pts) / len(a_pts)
    d_ba = sum(point_to_polyline_dist(p, a_pts, closed=True) for p in b_pts) / len(b_pts)
    return (d_ab + d_ba) / 2.0


class _ClosedPolylineIndex:
    """闭合折线线段的均匀网格索引：点到折线的最近距离查询（精确、确定性）。

    与 graph.LocalFrame 同款思路：线段登记到其包围盒覆盖的格子；查询时按
    Chebyshev 环由内向外扫描，一旦“更外环的下界（k×cell）不小于当前最优”
    即可停止——任何未扫描线段都不可能更近，因此结果与全量扫描逐位一致。
    """

    def __init__(self, pts: list[tuple[float, float]]) -> None:
        n = len(pts)
        segs: list[tuple[float, float, float, float]] = []
        total = 0.0
        for i in range(n):
            ax, ay = pts[i]
            bx, by = pts[(i + 1) % n]
            segs.append((ax, ay, bx, by))
            total += math.hypot(bx - ax, by - ay)
        cell = max(total / 32.0, 1e-9)  # 粗格子：远查询点按环扫描的代价随 cell 增大而下降
        self._cell = cell
        self._segs = segs
        self._grid: dict[tuple[int, int], list[int]] = {}
        for idx, (ax, ay, bx, by) in enumerate(segs):
            for cx in range(math.floor(min(ax, bx) / cell), math.floor(max(ax, bx) / cell) + 1):
                for cy in range(math.floor(min(ay, by) / cell), math.floor(max(ay, by) / cell) + 1):
                    self._grid.setdefault((cx, cy), []).append(idx)

    def dist(self, px: float, py: float) -> float:
        cell = self._cell
        segs, grid = self._segs, self._grid
        cx0, cy0 = math.floor(px / cell), math.floor(py / cell)
        best2 = float("inf")
        k = 0
        while True:
            for i in range(-k, k + 1):
                for j in range(-k, k + 1):
                    if max(abs(i), abs(j)) != k:
                        continue  # 只扫当前环
                    for idx in grid.get((cx0 + i, cy0 + j), ()):
                        ax, ay, bx, by = segs[idx]
                        dx, dy = bx - ax, by - ay
                        l2 = dx * dx + dy * dy
                        if l2 <= 0.0:
                            qx, qy = ax, ay
                        else:
                            t = min(max(((px - ax) * dx + (py - ay) * dy) / l2, 0.0), 1.0)
                            qx, qy = ax + t * dx, ay + t * dy
                        ex, ey = px - qx, py - qy
                        best2 = min(best2, ex * ex + ey * ey)
            # 更外环（ring ≥ k+1）内线段到查询点的距离 ≥ k×cell：下界已不小于最优即可停
            if best2 <= (k * cell) ** 2:
                return math.sqrt(best2)
            k += 1


def _track_to_plane(track: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    """(lat, lon) 轨迹 → 本地等距圆柱米制平面（以轨迹均值点为原点）。"""
    lat0 = sum(float(p[0]) for p in track) / len(track)
    lon0 = sum(float(p[1]) for p in track) / len(track)
    kx = math.radians(1.0) * 6371008.8 * math.cos(math.radians(lat0))
    ky = math.radians(1.0) * 6371008.8
    return [((float(p[1]) - lon0) * kx, (float(p[0]) - lat0) * ky) for p in track]


def similarity_from_chamfer(chamfer_m: float, radius_m: float, scale_ratio: float = 0.25) -> float:
    """chamfer（与轮廓同单位的平均距离）→ 相似度 ∈ [0, 1]。

    统一公式 clamp(1 − chamfer / (scale_ratio × R), 0, 1)，fit 引擎与
    shape_similarity 共用；scale_ratio 越小打分越严（默认 0.25：偏差达到
    四分之一半径即 0 分）。radius_m ≤ 0 时返回 0.0。
    """
    if radius_m <= 0:
        return 0.0
    return min(1.0, max(0.0, 1.0 - chamfer_m / (scale_ratio * radius_m)))


def shape_similarity(
    track: Sequence[tuple[float, float]],
    outline: Sequence[tuple[float, float]],
    *,
    rotations: int = 24,
) -> float:
    """库内轨迹与目标轮廓的相似度 ∈ [0, 1]；尺度/平移/旋转无关、确定性。

    轨迹投影到米制 → normalize_closed 归一化（内部按弧长重采样 256 点）→
    在 rotations 个均布角度上取对称 chamfer 最小 → 相似度 = clamp(1 − chamfer
    / 0.25, 0, 1)（归一化半径为 1，与 fit 引擎共用 similarity_from_chamfer）。
    两个固定折线各建一次网格索引，逐旋转只旋转查询点（+θ 的轨迹点查轮廓、
    −θ 的轮廓点查轨迹，与旋转整条折线逐位等价），结果与全量扫描一致。
    退化轨迹（少于 3 点）返回 0.0。
    """
    if len(track) < 3 or len(outline) < 3 or rotations <= 0:
        return 0.0
    try:
        norm_track, _, _ = normalize_closed(_track_to_plane(track))
        norm_outline, _, _ = normalize_closed([(float(p[0]), float(p[1])) for p in outline])
    except ValueError:  # 周长为 0 的退化输入
        return 0.0
    idx_track = _ClosedPolylineIndex(norm_track)
    idx_outline = _ClosedPolylineIndex(norm_outline)
    best = float("inf")
    for k in range(rotations):
        theta = 2 * math.pi * k / rotations
        cos_t, sin_t = math.cos(theta), math.sin(theta)
        d1 = sum(
            idx_outline.dist(x * cos_t - y * sin_t, x * sin_t + y * cos_t) for x, y in norm_track
        ) / len(norm_track)
        # 旋转 −θ：与轨迹旋转 +θ 后“轮廓点到轨迹的最近距离”逐位等价
        d2 = sum(
            idx_track.dist(x * cos_t + y * sin_t, -x * sin_t + y * cos_t) for x, y in norm_outline
        ) / len(norm_outline)
        best = min(best, (d1 + d2) / 2.0)
    return similarity_from_chamfer(best, 1.0)
