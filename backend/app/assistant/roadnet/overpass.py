"""Overpass API 数据源：查询构造、响应解析、多镜像 failover 客户端。

实测事实（doc/plans/M9-creative.md「已查实的事实」）：
- 公共实例常满载：mail.ru 镜像直连最稳，主站 overpass-api.de 拒绝通用 UA（406）；
- 经系统代理访问会把可用镜像拖到 504，故 trust_env 默认 False（直连，不走系统代理）。
安全：每次请求前对该镜像 URL 过 assert_safe_external_url（拒绝内网/环回/保留地址）；
SQL 无涉；凭据无涉。
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

import httpx

from app.core.http import assert_safe_external_url

# (south, west, north, east)，量化后的浮点度数（见 service.bbox_for）
BBox = tuple[float, float, float, float]

MAX_BODY_BYTES = 64 * 1024 * 1024  # 响应体超过 64 MiB 视为该镜像失败
_EXCLUDED_HIGHWAY = ("^(motorway|trunk|motorway_link|trunk_link|construction|proposed"
                     "|raceway|bus_guideway|escape)$")
_FOOT_BLOCKED = frozenset({"no", "private", "use_sidepath"})
_REMARK_FAIL = ("error", "memory", "timed out")  # 200 但 remark 报错/内存不足/超时 → 该镜像失败
_RETRY_STATUS = frozenset({429, 502, 503, 504})  # 过载类状态：换镜像重试


class RoadNetUnavailable(RuntimeError):
    """全部镜像的重试轮次用尽（或查询被服务端立即拒绝）；summary 为各镜像状态摘要。"""

    def __init__(self, summary: str) -> None:
        super().__init__(summary)
        self.summary = summary


@dataclass(frozen=True, slots=True)
class RawWay:
    """数据源产出的原始路段：OSM way（source="osm"，id=way id）或库内轨迹折线。

    points 为依序 (lat, lon) 元组（WGS-84）；共享坐标即天然相交（OSM 共享节点坐标完全相同）。
    """

    source: str  # "osm"（地图路网）| "track"（库内可行走轨迹）
    source_id: str  # OSM way id 字符串 或 routes.id 字符串
    highway: str
    name: str | None
    sac_scale: str | None
    via_ferrata: bool
    points: tuple[tuple[float, float], ...]  # (lat, lon)
    id: int  # OSM way id；库内轨迹固定 0（排序键用 (source, id, source_id) 兜底）


def build_query(s: float, w: float, n: float, e: float) -> str:
    """Overpass QL：bbox 内全部可行走 highway（排除机动车道/在建/比赛道等）。"""
    return (
        "[out:json][timeout:60];"
        f'way[highway][highway!~"{_EXCLUDED_HIGHWAY}"]({s:.6f},{w:.6f},{n:.6f},{e:.6f});'
        "out geom tags;"
    )


def parse_response(data: dict) -> list[RawWay]:
    """Overpass JSON → RawWay 列表（纯函数）。

    丢弃：非 way 元素、缺 id、无 highway 标签、几何点 < 2、foot ∈ {no, private, use_sidepath}；
    按 way id 升序输出（确定性）。查询按 [highway] 过滤，正常响应均含 highway 标签。
    """
    ways: list[RawWay] = []
    for element in data.get("elements", []):
        if not isinstance(element, dict) or element.get("type") != "way" or "id" not in element:
            continue
        tags = element.get("tags") or {}
        highway = tags.get("highway")
        if not highway or tags.get("foot") in _FOOT_BLOCKED:
            continue
        points: list[tuple[float, float]] = []
        for g in element.get("geometry") or []:
            if isinstance(g, dict) and "lat" in g and "lon" in g:
                points.append((float(g["lat"]), float(g["lon"])))
        if len(points) < 2:
            continue
        ways.append(RawWay(source="osm", source_id=str(element["id"]), highway=str(highway),
                           name=tags.get("name"), sac_scale=tags.get("sac_scale"),
                           via_ferrata=tags.get("via_ferrata") == "yes",
                           points=tuple(points), id=int(element["id"])))
    ways.sort(key=lambda way: way.id)
    return ways


class OverpassClient:
    """多镜像 Overpass 客户端。

    语义：429/502/503/504/超时/网络错误/200 但错误性 remark/响应超 64MiB → 换下一个镜像；
    一轮全败 → 按退避序列 sleep 后重试；全部用尽 → RoadNetUnavailable（带各镜像状态摘要）。
    HTTP 400 → 立即 RoadNetUnavailable（查询本身有误，重试无意义）。
    每次请求前对该镜像 URL 调 assert_safe_external_url：内网/保留地址在发请求前被拒。
    """

    def __init__(self, base_urls: Sequence[str], user_agent: str, *, contact: str = "",
                 transport: httpx.AsyncBaseTransport | None = None,
                 backoff_s: Sequence[float] = (1.0, 2.0, 4.0), timeout_s: float = 90.0,
                 trust_env: bool = False,
                 sleep: Callable[[float], Awaitable[None]] | None = None) -> None:
        self.base_urls = [u for u in base_urls if u]
        if not self.base_urls:
            raise ValueError("OverpassClient 需要至少一个镜像 URL")
        self.user_agent = user_agent
        self.contact = contact
        self._transport = transport
        self.backoff_s = tuple(backoff_s)
        self.timeout_s = timeout_s
        self.trust_env = trust_env
        self._sleep = sleep if sleep is not None else asyncio.sleep

    @property
    def _user_agent(self) -> str:
        # Overpass 拒绝不可识别的通用 UA（实测 406），要求可识别 UA + 联系方式
        return f"{self.user_agent} (contact: {self.contact})" if self.contact else self.user_agent

    async def fetch_ways(self, bbox: BBox) -> list[RawWay]:
        """抓取 bbox 内路网 ways；全镜像重试用尽抛 RoadNetUnavailable。"""
        query = build_query(*bbox)
        failures: dict[str, str] = {}  # host → 最近一次失败原因（状态摘要）
        async with httpx.AsyncClient(transport=self._transport, timeout=self.timeout_s,
                                     trust_env=self.trust_env,
                                     headers={"User-Agent": self._user_agent}) as client:
            for round_idx in range(len(self.backoff_s) + 1):
                if round_idx:
                    await self._sleep(self.backoff_s[round_idx - 1])
                for url in self.base_urls:
                    assert_safe_external_url(url)  # 发请求前强校验：拒绝内网/保留地址
                    host = httpx.URL(url).host
                    try:
                        resp = await client.post(url, data={"data": query})
                    except httpx.HTTPError as exc:  # 超时/连接失败等网络错误
                        failures[host] = f"网络错误({type(exc).__name__})"
                        continue
                    status = resp.status_code
                    if status == 400:
                        raise RoadNetUnavailable(f"{host} → HTTP 400（查询语句可能有误）")
                    if status != 200:
                        failures[host] = f"HTTP {status}"
                        continue
                    if len(resp.content) > MAX_BODY_BYTES:
                        failures[host] = f"响应超 {MAX_BODY_BYTES // (1024 * 1024)}MiB"
                        continue
                    try:
                        data = resp.json()
                    except ValueError:  # JSONDecodeError
                        failures[host] = "响应非 JSON"
                        continue
                    remark = str(data.get("remark") or "") if isinstance(data, dict) else ""
                    if any(marker in remark.lower() for marker in _REMARK_FAIL):
                        failures[host] = f"remark: {remark[:80]}"
                        continue
                    return parse_response(data)
        summary = "；".join(f"{host} {reason}" for host, reason in sorted(failures.items()))
        raise RoadNetUnavailable(
            f"Overpass 全部镜像不可用（{summary}），重试 {len(self.backoff_s)} 轮后放弃")
