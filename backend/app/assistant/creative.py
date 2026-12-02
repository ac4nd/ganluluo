"""创意轨迹拼接引擎：形状边 → 轨迹池真实段匹配 → 相似变换对齐 → 拼接。

纯函数核心（无 IO/DB/网络），同输入逐字节同输出（确定性）。真实段不足的边
生成直线插值合成段并诚实标注 kind="synthetic"，不冒充真实轨迹。

平面近似约定：引擎内部统一用 (x=lon, y=lat) 平面坐标做向量运算（角度/比例），
输入输出点仍为 {"lat","lon"} 字典。MVP 尺度（scale_km≈8）下平面近似足够。
"""
import itertools
import math
from dataclasses import dataclass

from app.assistant.shapes import build_shape
from app.domains.sports.geo import haversine_m

# 段匹配阈值：合成位移与目标边夹角 <45°、长度比例 0.5-2.0 倍
_MATCH_MAX_ANGLE_DEG = 45.0
_MATCH_MIN_RATIO = 0.5
_MATCH_MAX_RATIO = 2.0
_KM_PER_DEG_LAT = 111.0
_SYNTH_POINTS = 8  # 合成段两点线性插值的采样数


@dataclass
class TrackPts:
    """轨迹池条目：路线 id/名 + 轨迹点列（{"lat","lon"} 键）。"""

    route_id: int
    route_name: str
    points: list[dict[str, float]]


@dataclass
class Segment:
    """拼接下来的一段：real=真实轨迹段（带来源路线）、synthetic=合成衔接段。"""

    kind: str
    route_id: int | None
    route_name: str | None
    points: list[dict[str, float]]
    km: float


@dataclass
class CreativeRoute:
    """创意路线结果：分段列表 + 总里程 + 真实段覆盖度。"""

    shape: str
    segments: list[Segment]
    total_km: float
    coverage: float  # 真实段 km / 总 km，∈[0,1]


def _haversine_km(a: dict[str, float], b: dict[str, float]) -> float:
    """两轨迹点（{"lat","lon"}）间大圆距离（km），复用 sports.geo 标准公式。"""
    return haversine_m(a["lat"], a["lon"], b["lat"], b["lon"]) / 1000.0


def _seg_km(points: list[dict[str, float]]) -> float:
    """段里程：逐相邻点 haversine 累加（km）。"""
    return sum(_haversine_km(a, b) for a, b in itertools.pairwise(points))


def _transform(
    src: list[tuple[float, float]],
    dst_a: tuple[float, float],
    dst_b: tuple[float, float],
) -> list[tuple[float, float]]:
    """相似变换：把 src 子轨迹对齐到边 dst_a→dst_b。

    设计约定：src 子轨迹的合成位移向量与 dst 边对齐——缩放 s=|dst_vec|/|src_vec|、
    旋转 θ=angle(dst_vec)−angle(src_vec)、平移对齐 dst_a；比例缩放下 src[0]→dst_a
    且 src[-1] 自然落到 dst_b（src 子轨迹首尾不必预先等于 dst 端点）。
    src 位移为零向量时退化为纯平移（全部点随 src[0] 移到 dst_a）。
    """
    (sx0, sy0), (sx1, sy1) = src[0], src[-1]
    src_vec = (sx1 - sx0, sy1 - sy0)
    dst_vec = (dst_b[0] - dst_a[0], dst_b[1] - dst_a[1])
    src_len = math.hypot(*src_vec)
    scale, cos_t, sin_t = 1.0, 1.0, 0.0
    if src_len > 0.0:
        scale = math.hypot(*dst_vec) / src_len
        theta = math.atan2(dst_vec[1], dst_vec[0]) - math.atan2(src_vec[1], src_vec[0])
        cos_t, sin_t = math.cos(theta), math.sin(theta)
    out = []
    for x, y in src:
        rx, ry = x - sx0, y - sy0
        out.append((
            dst_a[0] + scale * (rx * cos_t - ry * sin_t),
            dst_a[1] + scale * (rx * sin_t + ry * cos_t),
        ))
    return out


def _match_edge(
    edge_a: tuple[float, float],
    edge_b: tuple[float, float],
    pool: list[TrackPts],
    used_route_ids: set[int],
) -> Segment | None:
    """为一条形状边（(lon,lat) 平面端点）在轨迹池中找方向/长度最相近的连续子轨迹。

    对每条路线（跳过 used_route_ids）枚举长度 ≥2 的连续位移子序列，窗口合成向量
    w 需满足 angle(w, v) <45° 且 0.5|v| ≤ |w| ≤ 2.0|v|，取夹角最小者（并列取先
    枚举者，保证确定性）。复杂度：位移前缀和使窗口查询 O(1)，每边 O(m²)；
    MVP 池小（2-3 条路线 × 每条 ≤500 点）可接受。
    """
    vec = (edge_b[0] - edge_a[0], edge_b[1] - edge_a[1])
    vec_len = math.hypot(*vec)
    if vec_len == 0.0:
        return None
    best: tuple[float, list[dict[str, float]], int, str] | None = None
    for track in pool:
        if track.route_id in used_route_ids:
            continue
        pts = track.points
        m = len(pts) - 1  # 相邻位移向量数
        if m < 2:
            continue  # 无法构成长度 ≥2 的连续窗口
        # 位移前缀和：(dlon, dlat) 平面，任意连续窗口合成向量 O(1) 查询
        prefix: list[tuple[float, float]] = [(0.0, 0.0)]
        for i in range(m):
            prefix.append((
                prefix[-1][0] + pts[i + 1]["lon"] - pts[i]["lon"],
                prefix[-1][1] + pts[i + 1]["lat"] - pts[i]["lat"],
            ))
        for k in range(2, m + 1):  # 窗口覆盖 k 个位移（k+1 个点）
            for start in range(m - k + 1):
                w = (
                    prefix[start + k][0] - prefix[start][0],
                    prefix[start + k][1] - prefix[start][1],
                )
                w_len = math.hypot(*w)
                if w_len == 0.0 or not (
                    _MATCH_MIN_RATIO * vec_len <= w_len <= _MATCH_MAX_RATIO * vec_len
                ):
                    continue
                cos_ang = (w[0] * vec[0] + w[1] * vec[1]) / (w_len * vec_len)
                angle = math.degrees(math.acos(max(-1.0, min(1.0, cos_ang))))
                if angle < _MATCH_MAX_ANGLE_DEG and (best is None or angle < best[0]):
                    src = [(p["lon"], p["lat"]) for p in pts[start : start + k + 1]]
                    moved = _transform(src, edge_a, edge_b)
                    seg_pts = [{"lat": y, "lon": x} for x, y in moved]
                    best = (angle, seg_pts, track.route_id, track.route_name)
    if best is None:
        return None
    _, seg_pts, route_id, route_name = best
    return Segment(
        kind="real", route_id=route_id, route_name=route_name, points=seg_pts, km=_seg_km(seg_pts)
    )


def _synthetic_segment(a: tuple[float, float], b: tuple[float, float]) -> Segment:
    """合成衔接段：边两端点线性插值 _SYNTH_POINTS 个采样，诚实标注 synthetic。"""
    (a_lat, a_lon), (b_lat, b_lon) = a, b
    points = [
        {
            "lat": a_lat + (b_lat - a_lat) * j / (_SYNTH_POINTS - 1),
            "lon": a_lon + (b_lon - a_lon) * j / (_SYNTH_POINTS - 1),
        }
        for j in range(_SYNTH_POINTS)
    ]
    return Segment(kind="synthetic", route_id=None, route_name=None, points=points, km=_seg_km(points))


def build_creative_route(
    shape_name: str,
    pool: list[TrackPts],
    origin: tuple[float, float] = (31.0, 119.0),
    scale_km: float = 8.0,
) -> CreativeRoute:
    """形状名 + 轨迹池 → 拼接创意路线（纯函数，确定性输出）。

    形状归一化点列以 origin 为中心、scale_km 为幅宽映射到地理坐标
    （lat: km/111、lon: km/(111·cos(origin_lat))）；逐边先匹配真实段，
    未命中的边生成合成段补齐。未知形状抛 ValueError("未知形状")。
    """
    unit_pts = build_shape(shape_name)
    lat0, lon0 = origin
    lon_km_per_deg = _KM_PER_DEG_LAT * math.cos(math.radians(lat0))
    geo_pts = [
        (
            lat0 + y * scale_km / _KM_PER_DEG_LAT,
            lon0 + x * scale_km / lon_km_per_deg,
        )
        for x, y in unit_pts
    ]
    segments: list[Segment] = []
    for i in range(len(geo_pts) - 1):
        a_lat, a_lon = geo_pts[i]
        b_lat, b_lon = geo_pts[i + 1]
        # used_route_ids 每边传空集：MVP 贪心每边独立选段、允许复用同一路线
        # （M9 计划 Self-Review 已记录；按路线去重留作后续票）
        seg = _match_edge((a_lon, a_lat), (b_lon, b_lat), pool, set())
        if seg is None:
            seg = _synthetic_segment((a_lat, a_lon), (b_lat, b_lon))
        segments.append(seg)
    total_km = sum(s.km for s in segments)
    real_km = sum(s.km for s in segments if s.kind == "real")
    coverage = real_km / total_km if total_km > 0 else 0.0
    return CreativeRoute(shape=shape_name, segments=segments, total_km=total_km, coverage=coverage)
