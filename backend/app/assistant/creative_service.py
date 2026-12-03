"""形状路线服务（M9 creative）：现成形状路线检索、路网拟合生成、客户端 payload 与摘要。

三级漏斗的数据层：
- 一/二级 `find_shape_routes`：库内现成路线 = 轨迹几何相似度（≥ min_similarity）
  ∪ 名称严格匹配（detect_shape_in_name）；给定 origin 时只保留位置已知且在
  radius_km 内的路线（任一轨迹点或 start_lat/lon 命中），位置未知一律排除；
- 三级 `generate`：load_network 取起点附近路网 → fit_shape_by_name 拟合 →
  CreativeRoute 落库（WGS-84 原样 JSON）；
- `display_payload`：客户端 payload 的唯一出口（SSE creative 事件与 API 共用），
  所有坐标 WGS-84 → GCJ-02（小程序底图为腾讯 GCJ-02 地图）；
- `export_track`：形状路线 → GPX / KML / KMZ 下载文件（坐标同样取落库的 WGS-84，
  按真实步行顺序：接驳去程 → 环线 → 接驳回程）。

SQL 一律 ORM select + 绑定参数；名称过滤在 Python 侧对 published 路线的
瘦身查询（Route.id, Route.name）完成。几何/相似度引擎（shapes/shapefit）与本
模块无耦合，替换引擎不动对话层。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.gcj02 import wgs84_to_gcj02
from app.assistant.roadnet.service import load_network
from app.assistant.shapefit.fit import ShapeFit, fit_shape_by_name
from app.assistant.shapefit.graph import haversine_m
from app.assistant.shapefit.similarity import shape_similarity
from app.assistant.shapes import SHAPE_LABELS, build_shape, detect_shape_in_name
from app.assistant.tools import route_card
from app.domains.sports.gpx_export import Point
from app.domains.sports.track_format import TRACK_FORMATS, build_track_file
from app.models.creative import CreativeRoute
from app.models.route import Route
from app.models.user import User

# 一/二级检索上限：现成路线卡片最多返回条数
MATCH_CAP = 10

# 名称匹配候选的瘦身查询列（名称过滤在 Python 侧做，track 坐标列供 origin 过滤）
_NAME_COLUMNS = (Route.id, Route.name, Route.start_lat, Route.start_lon, Route.track_points)


@dataclass(frozen=True, slots=True)
class ShapeRouteMatch:
    """一条现成形状路线：basis="track"（几何相似度）/ "name"（名称严格匹配）。"""

    route: Route
    similarity: float | None
    basis: Literal["track", "name"]


def _track_coords(route: Route) -> list[tuple[float, float]]:
    """track_points JSON → (lat, lon) 列表；单点畸形只丢该点。"""
    pts: list[tuple[float, float]] = []
    for p in route.track_points or []:
        try:
            pts.append((float(p["lat"]), float(p["lon"])))
        except (KeyError, TypeError, ValueError):
            continue
    return pts


def _location_points(route: Route) -> list[tuple[float, float]]:
    """路线的位置证据点：全部轨迹点 + 起点（origin 过滤用）。"""
    pts = _track_coords(route)
    if route.start_lat is not None and route.start_lon is not None:
        pts.append((float(route.start_lat), float(route.start_lon)))
    return pts


def _near_origin(route: Route, origin: tuple[float, float], radius_km: float) -> bool:
    """位置已知且任一证据点（轨迹点或起点）落在 origin 的 radius_km 内。"""
    limit_m = radius_km * 1000.0
    return any(haversine_m(p[0], p[1], origin[0], origin[1]) <= limit_m
               for p in _location_points(route))


async def find_shape_routes(
    session: AsyncSession,
    shape: str,
    origin: tuple[float, float] | None = None,
    radius_km: float = 50.0,
    *,
    min_similarity: float = 0.5,
) -> list[ShapeRouteMatch]:
    """库内现成形状路线：几何相似度命中 ∪ 名称严格命中。

    origin 给定时做就近过滤（见模块 docstring），位置未知的路线排除；
    返回顺序：几何命中按相似度降序在前，名称命中在后（各自 id 升序），
    按路线 id 去重（同一 id 几何命中优先），最多 MATCH_CAP 条。
    """
    outline = build_shape(shape)
    # 几何：published 且 track_points 非空（SQL 先过滤 NULL，Python 再确认非空列表）
    stmt = select(Route).where(Route.status == "published",
                               Route.track_points.is_not(None)).order_by(Route.id)
    tracks: list[ShapeRouteMatch] = []
    for route in (await session.execute(stmt)).scalars():
        pts = _track_coords(route)
        if len(pts) < 3:
            continue
        if origin is not None and not _near_origin(route, origin, radius_km):
            continue
        similarity = shape_similarity(pts, outline)
        if similarity >= min_similarity:
            tracks.append(ShapeRouteMatch(route=route, similarity=similarity, basis="track"))
    tracks.sort(key=lambda m: (-(m.similarity or 0.0), m.route.id))

    # 名称：published 全集瘦身查询，Python 侧严格模式过滤
    slim = select(*_NAME_COLUMNS).where(Route.status == "published").order_by(Route.id)
    rows = (await session.execute(slim)).all()
    name_ids = [row.id for row in rows if detect_shape_in_name(row.name) == shape]
    names: list[ShapeRouteMatch] = []
    if name_ids:
        full = select(Route).where(Route.id.in_(name_ids)).order_by(Route.id)
        for route in (await session.execute(full)).scalars():
            if origin is not None and not _near_origin(route, origin, radius_km):
                continue
            names.append(ShapeRouteMatch(route=route, similarity=None, basis="name"))

    seen: set[int] = set()
    matches: list[ShapeRouteMatch] = []
    for m in (*tracks, *names):
        if m.route.id in seen:
            continue
        seen.add(m.route.id)
        matches.append(m)
    return matches[:MATCH_CAP]


def route_cards(matches: list[ShapeRouteMatch]) -> list[dict]:
    """现成路线 → 与 search_routes_for 同形状的路线卡（前端 cards 渲染不变）。

    match：几何命中 = 相似度百分比；名称命中 = None（前端隐藏匹配度徽标）。
    """
    return [route_card(m.route, None if m.similarity is None else round(m.similarity * 100))
            for m in matches]


async def generate(
    session: AsyncSession,
    user: User,
    shape: str,
    origin: tuple[float, float],
    *,
    radius_m: float = 600.0,
    start_mode: str = "center",
) -> CreativeRoute:
    """三级：加载 origin 附近路网并拟合形状轨迹，结果落库（WGS-84）。

    路网抓取半径取 max(1280, 1.6 × radius_m)：覆盖最大一档放置（1.33×）的寻路范围，
    且默认尺寸下固定为 1280——附近请求共享同一缓存键。
    抛出的 RoadNetUnavailable / ValueError（URL 守卫、配置、纬度越界）/
    ShapeFitError 由调用方分别映射为用户文案与错误事件。
    """
    graph = await load_network(session, origin[0], origin[1], max(1280.0, radius_m * 1.6))
    fit = fit_shape_by_name(shape, graph, origin, radius_m=radius_m, start_mode=start_mode)
    row = CreativeRoute(
        user_id=user.id,
        shape=shape,
        origin_lat=origin[0],
        origin_lon=origin[1],
        radius_m=fit.radius_m,
        similarity=fit.similarity,
        loop_km=fit.loop_km,
        access_km=fit.access_km,
        total_km=fit.total_km,
        connector_km=fit.connector_km,
        has_climb=fit.has_climb,
        warnings=list(fit.warnings),
        result=fit.to_dict(),
    )
    session.add(row)
    await session.commit()
    return row


def display_payload(row_or_fit: CreativeRoute | ShapeFit, *, row_id: int) -> dict:
    """客户端 payload（SSE creative 事件与 API 的唯一出口）。

    入参为落库行（读 result JSON）或 ShapeFit；所有坐标 WGS-84 → GCJ-02。
    bounds 为 [min_lat, min_lon, max_lat, max_lon]，四值各取对角点的 GCJ-02 分量。
    """
    data: dict[str, Any] = (
        row_or_fit.to_dict() if isinstance(row_or_fit, ShapeFit) else dict(row_or_fit.result))

    def xy(point: list[float] | tuple[float, float]) -> list[float]:
        lat, lon = wgs84_to_gcj02(float(point[0]), float(point[1]))
        return [lat, lon]

    min_lat, min_lon, max_lat, max_lon = (float(v) for v in data["bounds"])
    sw = wgs84_to_gcj02(min_lat, min_lon)
    ne = wgs84_to_gcj02(max_lat, max_lon)
    return {
        "id": row_id,
        "shape": data["shape"],
        "shape_label": SHAPE_LABELS.get(data["shape"], data["shape"]),
        "radius_m": data["radius_m"],
        "rotation_deg": data["rotation_deg"],
        "similarity": data["similarity"],
        "fit_ratio": data.get("fit_ratio"),  # 贴合率：早期落库行可能没有
        "loop_km": data["loop_km"],
        "access_km": data["access_km"],
        "total_km": data["total_km"],
        "connector_km": data["connector_km"],
        "detour_ratio": data["detour_ratio"],
        "anchors_total": data["anchors_total"],
        "anchors_dropped": data["anchors_dropped"],
        "has_climb": data["has_climb"],
        "warnings": list(data["warnings"]),
        "center": xy(data["center"]),
        "bounds": [sw[0], sw[1], ne[0], ne[1]],
        "coords": "gcj02",
        "outline": [xy(p) for p in data["outline"]],
        "segments": [
            {
                "kind": seg["kind"],
                "points": [xy(p) for p in seg["points"]],
                "km": seg["km"],
                "climb": seg["climb"],
                "labels": list(seg["labels"]),
            }
            for seg in data["segments"]
        ],
    }


def summary_text(payload: dict) -> str:
    """生成结果 → 聊天气泡摘要（服务端组织，非 LLM 文案）。"""
    label = str(payload.get("shape_label") or payload.get("shape") or "")
    percent = round(float(payload.get("similarity") or 0.0) * 100)
    total_km = float(payload.get("total_km") or 0.0)
    text = f"在附近路网中规划出一条{label}路线：约 {total_km:.1f} km，与目标形状相似度 {percent}%"
    fit_ratio = payload.get("fit_ratio")
    if fit_ratio is not None:
        text += f"、贴合率 {round(float(fit_ratio) * 100)}%"
    connector_km = float(payload.get("connector_km") or 0.0)
    if connector_km > 0:
        text += f"。有 {connector_km:.1f} km 为直线连接，不可直接通行"
    else:
        text += "，全程沿路网可走"
    text += "。"
    if payload.get("has_climb"):
        text += "含需要攀爬的路段，注意安全。"
    for warning in payload.get("warnings") or []:
        text += f"\n{warning}"
    return text


def walking_segments(result: dict) -> list[list[Point]]:
    """落库结果（WGS-84）→ 按行走顺序的轨迹段：接驳去程 → 环线各段 → 接驳回程。

    展示时接驳段是"去程 + 回程"合写、排在环线之前（只为画图）；导出必须还原成
    真实步行顺序：起点 → 环线入口锚点 → 环线（闭合于入口）→ 原路返回起点。
    接驳为两点直线（展示无回程）时同样补上返回段。直线连接（connector）照常输出，
    由 export_gpx 在描述里告警。
    """
    segments = result.get("segments") or []
    if not segments:
        return []

    def pts(seg: dict) -> list[Point]:
        return [(float(p[0]), float(p[1]), None) for p in seg.get("points") or []]

    has_access = segments[0].get("kind") == "access"
    loop_pts = [pts(s) for s in (segments[1:] if has_access else segments) if s.get("points")]
    if not loop_pts or not has_access:
        return loop_pts
    access = pts(segments[0])
    entry = loop_pts[0][0][:2]
    cut = next((i for i, p in enumerate(access) if p[:2] == entry), len(access) - 1)
    out = access[: cut + 1]
    return [out, *loop_pts, list(reversed(out))]


def export_track(row: CreativeRoute, fmt: str = "gpx") -> tuple[str | bytes, str]:
    """形状路线 → (轨迹文件内容, 文件名)；fmt = gpx / kml / kmz。

    坐标取落库的 WGS-84 result（GPX/KML 标准），绝不用 GCJ-02 展示载荷；描述里带上
    相似度/贴合率/里程与全部告警（直线连接、攀爬），导入两步路、手表后仍能看到。
    未知格式 / 点列损坏/为空 → ValueError。
    """
    data: dict[str, Any] = dict(row.result)
    label = SHAPE_LABELS.get(str(data.get("shape") or row.shape), str(row.shape))
    name = f"{label}路线"
    fit_ratio = data.get("fit_ratio")
    desc = f"相似度 {round(float(data.get('similarity') or 0.0) * 100)}%"
    if fit_ratio is not None:
        desc += f"，贴合率 {round(float(fit_ratio) * 100)}%"
    desc += (f"，环线 {float(data.get('loop_km') or 0.0):.1f} km，"
             f"总长 {float(data.get('total_km') or 0.0):.1f} km")
    connector_km = float(data.get("connector_km") or 0.0)
    if connector_km > 0:
        desc += f"；含 {connector_km:.1f} km 直线连接段，不可直接通行"
    if data.get("has_climb"):
        desc += "；含需要攀爬的路段"
    warnings = [str(w) for w in data.get("warnings") or []]
    if warnings:
        desc += "；" + "；".join(warnings)
    info = TRACK_FORMATS.get(fmt)
    if info is None:
        raise ValueError(f"不支持的轨迹格式：{fmt}")
    content, _ = build_track_file(fmt, name, walking_segments(data), description=desc)
    return content, f"{name}.{info.ext}"
