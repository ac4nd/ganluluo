from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from gpxpy.gpx import GPXException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.db import get_session
from app.domains.sports import route_service, track_service
from app.domains.sports.gpx_export import attachment_headers, segment_from_track_points
from app.domains.sports.route_schemas import RouteDetailOut, RouteIn, RouteOut, TrackSummaryOut
from app.domains.sports.track_format import TRACK_FORMATS, build_track_file
from app.models.user import User

router = APIRouter(prefix="/routes", tags=["routes"])


@router.get("", response_model=list[RouteOut])
async def list_routes(sport: str | None = None,
                      region: str | None = Query(None, description="地区关键词，匹配地区或路线名"),
                      difficulty_max: int | None = None, clarity: str | None = None,
                      created_after: str | None = Query(None, description="时间过滤下界 YYYY-MM-DD，只返回该日及以后创建的路线"),
                      sort: str | None = Query(None, description="排序方式：new=最新创建在前，points=轨迹标记最多在前"),
                      limit: int = Query(50, ge=1, le=200, description="分页大小（1-200，缺省 50）"),
                      offset: int = Query(0, ge=0, description="分页偏移（与 limit 组合翻页）"),
                      session: AsyncSession = Depends(get_session)) -> list[RouteOut]:
    try:
        rows = await route_service.list_routes(session, sport, region, difficulty_max, clarity,
                                               created_after, sort, limit=limit, offset=offset)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    return [RouteOut.model_validate(r) for r in rows]


@router.get("/{route_id}", response_model=RouteDetailOut)
async def get_route(route_id: int, session: AsyncSession = Depends(get_session)) -> RouteDetailOut:
    route = await route_service.get_route(session, route_id)
    if route is None:
        raise HTTPException(status_code=404, detail="路线不存在")
    return RouteDetailOut.model_validate(route)


async def _export_route(session: AsyncSession, route_id: int, fmt: str) -> Response:
    """GPX / KML / KMZ 三个下载端点共用的流程（口径见 download_route_gpx）。"""
    route = await route_service.get_route(session, route_id)
    if route is None:
        raise HTTPException(status_code=404, detail="路线不存在")
    info = TRACK_FORMATS[fmt]
    headers = attachment_headers(route.name, ext=fmt)
    original = await route_service.original_track_file(session, route, fmt)
    if original is not None:
        return Response(content=original, media_type=info.media_type, headers=headers)
    try:
        content, _ = build_track_file(fmt, route.name,
                                      [segment_from_track_points(route.track_points)])
    except ValueError:
        raise HTTPException(status_code=404, detail="该路线没有可导出的轨迹") from None
    return Response(content=content, media_type=info.media_type, headers=headers)


@router.get("/{route_id}/gpx")
async def download_route_gpx(route_id: int,
                             session: AsyncSession = Depends(get_session)) -> Response:
    """路线库 GPX 下载（WGS-84）。可见性与详情一致：按 id 看得到就能导出。

    已发布路线优先原样返回上传的原始文件（POST /tracks 落盘的那份，仅当它本身就是
    同一格式）；草稿、原始文件是别的格式、或文件丢失/损坏时，回退到库内简化点
    track_points（POST /routes/{id}/track 只落简化点、不落文件）。两处都没有可用
    轨迹点 → 404。
    """
    return await _export_route(session, route_id, "gpx")


@router.get("/{route_id}/kml")
async def download_route_kml(route_id: int,
                             session: AsyncSession = Depends(get_session)) -> Response:
    """路线库 KML 下载（KML 2.2，坐标 lon,lat[,ele]）；可见性与回退口径同 GPX 下载。"""
    return await _export_route(session, route_id, "kml")


@router.get("/{route_id}/kmz")
async def download_route_kmz(route_id: int,
                             session: AsyncSession = Depends(get_session)) -> Response:
    """路线库 KMZ 下载（仅含 doc.kml 的 zip）；可见性与回退口径同 GPX 下载。"""
    return await _export_route(session, route_id, "kmz")


@router.post("", response_model=RouteOut, status_code=201)
async def create_route(data: RouteIn, current: User = Depends(get_current_user),
                       session: AsyncSession = Depends(get_session)) -> RouteOut:
    route = await route_service.create_route(session, data)
    return RouteOut.model_validate(route)


@router.post("/{route_id}/track", response_model=TrackSummaryOut)
async def upload_track(route_id: int, request: Request,
                       session: AsyncSession = Depends(get_session)) -> TrackSummaryOut:
    """给已有路线上传轨迹：请求体是 GPX / KML / KMZ 的原始字节（按内容识别格式）。

    只落简化点与统计，不落原文件（要保留原文件走 POST /tracks）。
    """
    route = await route_service.get_route(session, route_id)
    if route is None:
        raise HTTPException(status_code=404, detail="路线不存在")
    body_bytes = await request.body()
    if len(body_bytes) > 1_000_000:  # 1MB 上限
        raise HTTPException(status_code=413, detail="轨迹文件过大")
    try:
        summary = await track_service.process_track(session, route, body_bytes)
    except (ValueError, GPXException) as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    return TrackSummaryOut(points=summary.points, distance_km=summary.distance_km,
                           climb_m=summary.climb_m, difficulty=summary.difficulty,
                           clarity=summary.clarity)
