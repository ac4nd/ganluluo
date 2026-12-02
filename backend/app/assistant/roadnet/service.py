"""路网装载服务：bbox 量化 → 进程内/磁盘缓存（只缓存 OSM ways）→ 并入库内轨迹 → NetworkGraph。

- bbox 以 (lat, lon) 为中心、半径 radius_m × 1.25 的外接矩形，各边向外量化到 0.002°
  （约 220 m）→ 附近请求共享同一缓存键；
- 缓存层级：进程内 LRU（≤ 32 项，TTL 7 天）→ 磁盘 JSON（原子写；坏文件/版本不符视为
  未命中）→ Overpass 多镜像抓取；
- 库内轨迹每次实时并入（不缓存，随上传增长）：published 且 track_points 非空的路线，
  Python 侧按 bbox 过滤（任一点入框即并入），攀爬线索从 warning/terrain 文本提取。
SQL 全部走 ORM select（绑定参数），无字符串拼接。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.roadnet.builder import build_graph
from app.assistant.roadnet.overpass import BBox, OverpassClient, RawWay
from app.assistant.shapefit.graph import EARTH_R_M, MAX_ABS_LAT, NetworkGraph
from app.core.config import Settings, get_settings
from app.models.route import Route

CACHE_VERSION = 1
BBOX_STEP_DEG = 0.002  # 约 220 m：量化网格，附近请求共享缓存键
RADIUS_FACTOR = 1.25  # 多抓 25% 余量：起点略偏/形状略大时无需重新抓取
MEMORY_MAX_ENTRIES = 32
MEMORY_TTL_S = 7 * 24 * 3600  # 进程内 TTL 7 天
# 库内轨迹的攀爬线索（OSM 标签之外的补充信息源）
_CLIMB_HINT_RE = re.compile(r"攀岩|攀爬|手脚并用")

_MEMORY: OrderedDict[str, tuple[float, tuple[RawWay, ...]]] = OrderedDict()


def bbox_for(lat: float, lon: float, radius_m: float) -> BBox:
    """中心点半径 → 向外量化到 0.002° 网格的 (s, w, n, e)。"""
    if abs(lat) > MAX_ABS_LAT:
        raise ValueError("纬度过高，等距圆柱近似不可用")
    radius = radius_m * RADIUS_FACTOR
    dlat = radius * 180.0 / (math.pi * EARTH_R_M)
    dlon = radius * 180.0 / (math.pi * EARTH_R_M * math.cos(math.radians(lat)))
    floor_step = math.floor((lat - dlat) / BBOX_STEP_DEG) * BBOX_STEP_DEG
    ceil_step = math.ceil((lat + dlat) / BBOX_STEP_DEG) * BBOX_STEP_DEG
    floor_lon = math.floor((lon - dlon) / BBOX_STEP_DEG) * BBOX_STEP_DEG
    ceil_lon = math.ceil((lon + dlon) / BBOX_STEP_DEG) * BBOX_STEP_DEG
    return (floor_step, floor_lon, ceil_step, ceil_lon)


def cache_key(bbox: BBox) -> str:
    """bbox → sha256[:16]；bbox 量化后逐项 3 位小数即精确，键稳定。"""
    text = ",".join(f"{v:.3f}" for v in bbox)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _memory_clear() -> None:
    _MEMORY.clear()


def _memory_get(key: str) -> tuple[RawWay, ...] | None:
    entry = _MEMORY.get(key)
    if entry is None:
        return None
    expires, ways = entry
    if time.monotonic() > expires:
        _MEMORY.pop(key, None)
        return None
    _MEMORY.move_to_end(key)  # LRU：命中移到队尾
    return ways


def _memory_put(key: str, ways: tuple[RawWay, ...]) -> None:
    _MEMORY[key] = (time.monotonic() + MEMORY_TTL_S, ways)
    _MEMORY.move_to_end(key)
    while len(_MEMORY) > MEMORY_MAX_ENTRIES:
        _MEMORY.popitem(last=False)


def _disk_path(cache_dir: Path, key: str) -> Path:
    return cache_dir / f"{key}.json"


def _disk_get(cache_dir: Path, key: str) -> tuple[RawWay, ...] | None:
    """读磁盘缓存；文件缺失/损坏/版本不符 → None（视为未命中）。"""
    try:
        payload = json.loads(_disk_path(cache_dir, key).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(payload, dict) or payload.get("version") != CACHE_VERSION:
        return None
    ways: list[RawWay] = []
    try:
        for item in payload["ways"]:
            ways.append(RawWay(
                source=item["source"], source_id=item["source_id"], highway=item["highway"],
                name=item.get("name"), sac_scale=item.get("sac_scale"),
                via_ferrata=bool(item.get("via_ferrata")),
                points=tuple((float(la), float(lo)) for la, lo in item["points"]),
                id=int(item["id"])))
    except (KeyError, TypeError, ValueError):
        return None
    return tuple(ways)


def _disk_put(cache_dir: Path, key: str, ways: tuple[RawWay, ...]) -> None:
    """原子写磁盘缓存（tmp + os.replace）；磁盘不可写时静默跳过（缓存是尽力而为）。"""
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": CACHE_VERSION,
            "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "ways": [{"source": w.source, "source_id": w.source_id, "highway": w.highway,
                      "name": w.name, "sac_scale": w.sac_scale, "via_ferrata": w.via_ferrata,
                      "points": [[la, lo] for la, lo in w.points], "id": w.id} for w in ways],
        }
        tmp = _disk_path(cache_dir, key).with_name(f"{key}.json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _disk_path(cache_dir, key))
    except OSError:
        pass


async def _track_ways(session: AsyncSession, bbox: BBox) -> tuple[RawWay, ...]:
    """库内可行走轨迹 → RawWay（每次实时查询，不缓存）。

    仅 published 且 track_points 非空；Python 侧按 bbox 过滤（任一点入框即整条并入）；
    warning/terrain 文本含 攀岩|攀爬|手脚并用 → via_ferrata=True（攀爬线索交给 fit 层标注）。
    """
    stmt = select(Route).where(Route.status == "published", Route.track_points.is_not(None))
    routes = (await session.execute(stmt)).scalars().all()
    s, w, n, e = bbox
    ways: list[RawWay] = []
    for route in routes:
        coords: list[tuple[float, float]] = []
        for point in route.track_points or []:
            try:
                coords.append((float(point["lat"]), float(point["lon"])))
            except (KeyError, TypeError, ValueError):
                continue  # 单点畸形只丢该点
        if len(coords) < 2:
            continue
        if not any(s <= la <= n and w <= lo <= e for la, lo in coords):
            continue
        text = " ".join([route.warning or "", *[str(t) for t in (route.terrain or [])]])
        ways.append(RawWay(source="track", source_id=str(route.id), highway="track_db",
                           name=route.name, sac_scale=None,
                           via_ferrata=bool(_CLIMB_HINT_RE.search(text)),
                           points=tuple(coords), id=0))
    return tuple(ways)


def _client_from_settings(settings: Settings) -> OverpassClient:
    return OverpassClient(settings.overpass_base_urls, settings.overpass_user_agent,
                          contact=settings.overpass_contact,
                          trust_env=settings.overpass_trust_env)


async def load_network(session: AsyncSession, lat: float, lon: float, radius_m: float, *,
                       client: OverpassClient | None = None,
                       cache_dir: str | Path | None = None) -> NetworkGraph:
    """起点附近路网：OSM ways（三级缓存）+ 库内轨迹 → NetworkGraph。

    `client` / `cache_dir` 仅供测试注入；生产路径从 Settings 构造。
    """
    settings = get_settings()
    overpass = client if client is not None else _client_from_settings(settings)
    directory = Path(cache_dir) if cache_dir is not None else Path(settings.roadnet_cache_dir)
    bbox = bbox_for(lat, lon, radius_m)
    key = cache_key(bbox)
    ways = _memory_get(key)
    if ways is None:
        ways = _disk_get(directory, key)
        if ways is None:
            ways = tuple(await overpass.fetch_ways(bbox))
            _memory_put(key, ways)
            _disk_put(directory, key, ways)
    track_ways = await _track_ways(session, bbox)
    return build_graph(list(ways) + list(track_ways))
