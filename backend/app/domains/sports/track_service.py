from dataclasses import dataclass

import gpxpy
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.sports.geo import (
    clarity_from_stats,
    difficulty_from_stats,
    douglas_peucker,
    haversine_m,
    points_to_elevation_profile,
    total_climb_m,
)
from app.domains.sports.track_format import detect_track_format, parse_kml_points, parse_kmz_points
from app.models.route import Route

MAX_TRACK_POINTS = 500


@dataclass
class TrackSummary:
    points: int
    distance_km: float
    climb_m: int
    difficulty: int
    clarity: str


def parse_gpx_points(gpx_text: str) -> list[tuple[float, float, float | None]]:
    gpx = gpxpy.parse(gpx_text)
    pts: list[tuple[float, float, float | None]] = []
    for track in gpx.tracks:
        for seg in track.segments:
            for p in seg.points:
                pts.append((p.latitude, p.longitude, p.elevation))
    return pts


def decode_utf8(data: bytes) -> str:
    """GPX 文本字节 → str（兼容 UTF-8 BOM）；不是 UTF-8 → ValueError。"""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("文件必须是 UTF-8 编码的文本") from exc


def parse_track_points(data: str | bytes,
                       fmt: str | None = None) -> list[tuple[float, float, float | None]]:
    """上传的轨迹内容 → 点列（GPX / KML / KMZ 统一入口）。

    str 输入视为 GPX 文本（兼容旧调用）；bytes 按 fmt 解析，fmt 缺省按内容探测。
    解析失败一律抛 ValueError / GPXException（由接口映射为 422）。
    """
    if isinstance(data, str):
        return parse_gpx_points(data)
    fmt = fmt or detect_track_format(data)
    if fmt == "gpx":
        return parse_gpx_points(decode_utf8(data))
    if fmt == "kml":
        return parse_kml_points(data)
    return parse_kmz_points(data)


async def process_track(session: AsyncSession, route: Route, data: str | bytes,
                        fmt: str | None = None) -> TrackSummary:
    """解析轨迹（GPX 文本，或 GPX/KML/KMZ 字节）→ 简化点、里程、爬升、难度、清晰度写回路线。"""
    raw = parse_track_points(data, fmt)
    if len(raw) < 2:
        raise ValueError("轨迹点不足")
    coords = [(lat, lon) for lat, lon, _ in raw]
    eles = [e for _, _, e in raw]
    simple = douglas_peucker(coords, eps_m=8.0)
    dist_m = sum(
        haversine_m(simple[i][0], simple[i][1], simple[i + 1][0], simple[i + 1][1])
        for i in range(len(simple) - 1)
    )
    distance_km = round(dist_m / 1000, 2)
    climb = total_climb_m(eles, threshold_m=10)
    difficulty = difficulty_from_stats(distance_km, climb)
    clarity = clarity_from_stats(len(raw), distance_km)
    # 简化点对齐高程（最近邻原始点高程），上限 500 点。douglas_peucker 返回的是
    # 输入点集的真子集，故可用 (lat, lon) -> ele 哈希表 O(1) 查表，替代全量线性扫描。
    ele_by_coord: dict[tuple[float, float], float | None] = {(la, lo): e for la, lo, e in raw}

    def nearest_ele(lat: float, lon: float) -> float | None:
        return ele_by_coord.get((lat, lon))
    kept: list[tuple[float, float, float | None]] = []
    if len(simple) <= MAX_TRACK_POINTS:
        kept = [(la, lo, nearest_ele(la, lo)) for la, lo in simple]
    else:
        # 均匀采样前 499 个点，末尾强制保留轨迹终点（总数不超过 500 点上限）。
        step = len(simple) / MAX_TRACK_POINTS
        for i in range(MAX_TRACK_POINTS - 1):
            la, lo = simple[int(i * step)]
            kept.append((la, lo, nearest_ele(la, lo)))
        if simple[-1] != kept[-1][:2]:
            kept.append((simple[-1][0], simple[-1][1], nearest_ele(simple[-1][0], simple[-1][1])))
    route.track_points = [{"lat": la, "lon": lo, "ele": e} for la, lo, e in kept]
    route.elevation = points_to_elevation_profile([(la, lo, e) for la, lo, e in kept])
    route.distance_km = distance_km
    route.climb_m = climb
    route.difficulty = difficulty
    route.clarity = clarity
    await session.commit()
    return TrackSummary(points=len(raw), distance_km=distance_km, climb_m=climb,
                        difficulty=difficulty, clarity=clarity)
