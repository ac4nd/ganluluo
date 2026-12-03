"""形状轨迹端点（M9 creative）：POST /assistant/creative 生成并落库、GET 归属查询与
GPX / KML / KMZ 下载。

与 chat SSE 同款短窗防刷（5/minute per-user）。错误映射（引擎/数据源异常 →
结构化错误体，而非 HTTPException.detail）：
- RoadNetUnavailable → 502 ROADNET_UNAVAILABLE（公共路网数据源不可用）；
- ValueError（URL 守卫/配置/纬度越界）→ 502 ROADNET_UNAVAILABLE（配置不可用）；
- ShapeFitError → 422，code 透传引擎错误码（EMPTY_NETWORK 等）。
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.assistant import creative_service
from app.assistant.gcj02 import gcj02_to_wgs84
from app.assistant.roadnet.overpass import RoadNetUnavailable
from app.assistant.shapefit.fit import ShapeFitError
from app.assistant.shapes import SHAPE_KEYWORDS
from app.core.db import get_session
from app.core.rate_limit import limiter, user_key
from app.domains.sports.gpx_export import attachment_headers
from app.domains.sports.track_format import TRACK_FORMATS
from app.models.creative import CreativeRoute
from app.models.user import User

router = APIRouter()


class CreativeIn(BaseModel):
    shape: str
    # 纬度上限 85°：本地米制坐标系在极地附近不可用（超过即 422，而不是误报成服务不可用）
    origin_lat: float = Field(ge=-85, le=85)
    origin_lon: float = Field(ge=-180, le=180)
    # 首选半径（km）：引擎在 0.8×–1.33× 间搜索并偏好该值，实际半径见响应 radius_m
    radius_km: float = Field(default=0.6, ge=0.2, le=3.0)
    start_mode: Literal["center", "edge"] = "center"
    coords: Literal["wgs84", "gcj02"] = "wgs84"


@router.post("/creative", status_code=201)
# 短窗防刷与 /assistant/chat 同款（路网抓取成本高）；超限 → main.py 429 handler。
@limiter.limit("5/minute", key_func=user_key)
async def create_creative(request: Request, body: CreativeIn,
                          user: User = Depends(get_current_user),
                          session: AsyncSession = Depends(get_session)) -> JSONResponse:
    if body.shape not in set(SHAPE_KEYWORDS.values()):
        raise HTTPException(status_code=422, detail="不支持的形状")
    lat, lon = body.origin_lat, body.origin_lon
    if body.coords == "gcj02":
        lat, lon = gcj02_to_wgs84(lat, lon)
    try:
        row = await creative_service.generate(session, user, body.shape, (lat, lon),
                                              radius_m=body.radius_km * 1000.0,
                                              start_mode=body.start_mode)
    except RoadNetUnavailable:
        return JSONResponse(status_code=502, content={
            "code": "ROADNET_UNAVAILABLE", "message": "路网服务暂时不可用，请稍后重试"})
    except ValueError:
        return JSONResponse(status_code=502, content={
            "code": "ROADNET_UNAVAILABLE", "message": "路网服务配置不可用"})
    except ShapeFitError as exc:
        return JSONResponse(status_code=422, content={"code": exc.code, "message": str(exc)})
    return JSONResponse(status_code=201,
                        content=creative_service.display_payload(row, row_id=row.id))


async def _owned_creative(session: AsyncSession, creative_id: int, user: User) -> CreativeRoute:
    # 按主键取行（参数绑定），再校验归属：他人的行与不存在的 id 一律 404（不泄露存在性）
    row = await session.get(CreativeRoute, creative_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="路线不存在")
    return row


@router.get("/creative/{creative_id}")
async def get_creative(creative_id: int, user: User = Depends(get_current_user),
                       session: AsyncSession = Depends(get_session)) -> dict:
    row = await _owned_creative(session, creative_id, user)
    return creative_service.display_payload(row, row_id=row.id)


async def _export_creative(session: AsyncSession, creative_id: int, user: User,
                           fmt: str) -> Response:
    """GPX / KML / KMZ 三个下载端点共用的流程（口径见 download_creative_gpx）。"""
    row = await _owned_creative(session, creative_id, user)
    info = TRACK_FORMATS[fmt]
    try:
        content, filename = creative_service.export_track(row, fmt)
    except ValueError:
        raise HTTPException(status_code=404, detail="该路线没有可导出的轨迹") from None
    return Response(content=content, media_type=info.media_type,
                    headers=attachment_headers(filename, ext=fmt))


@router.get("/creative/{creative_id}/gpx")
async def download_creative_gpx(creative_id: int, user: User = Depends(get_current_user),
                                session: AsyncSession = Depends(get_session)) -> Response:
    """形状路线 GPX 下载（仅本人；与详情同口径的 404）。

    坐标为落库的 WGS-84（不是展示用的 GCJ-02），按真实步行顺序输出：
    接驳去程 → 环线 → 接驳回程。
    """
    return await _export_creative(session, creative_id, user, "gpx")


@router.get("/creative/{creative_id}/kml")
async def download_creative_kml(creative_id: int, user: User = Depends(get_current_user),
                                session: AsyncSession = Depends(get_session)) -> Response:
    """形状路线 KML 下载（KML 2.2，坐标 lon,lat[,ele]）；归属与坐标口径同 GPX 下载。"""
    return await _export_creative(session, creative_id, user, "kml")


@router.get("/creative/{creative_id}/kmz")
async def download_creative_kmz(creative_id: int, user: User = Depends(get_current_user),
                                session: AsyncSession = Depends(get_session)) -> Response:
    """形状路线 KMZ 下载（仅含 doc.kml 的 zip）；归属与坐标口径同 GPX 下载。"""
    return await _export_creative(session, creative_id, user, "kmz")
