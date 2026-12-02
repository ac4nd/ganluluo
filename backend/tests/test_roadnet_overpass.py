"""Overpass 数据源：查询构造 / 响应解析 / 多镜像 failover / 请求前 URL 防护。"""
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs

import httpx
import pytest

from app.assistant.roadnet.overpass import (
    MAX_BODY_BYTES,
    OverpassClient,
    RoadNetUnavailable,
    build_query,
    parse_response,
)

URL1 = "https://8.8.8.8/api/interpreter"
URL2 = "https://9.9.9.9/api/interpreter"
BBOX = (22.544, 114.048, 22.556, 114.068)


def _way(id_: int, pts: list[tuple[float, float]], tags: dict) -> dict:
    return {"type": "way", "id": id_, "tags": tags,
            "geometry": [{"lat": la, "lon": lo} for la, lo in pts]}


def _ok_body() -> dict:
    return {"elements": [_way(7, [(22.545, 114.05), (22.546, 114.051)],
                              {"highway": "footway", "name": "栈道"})]}


def _sleep_recorder(slept: list[float]) -> Callable[[float], Awaitable[None]]:
    async def _sleep(seconds: float) -> None:
        slept.append(seconds)

    return _sleep


# ---------- build_query ----------

def test_build_query_exact_text():
    assert build_query(22.544, 114.048, 22.556, 114.068) == (
        '[out:json][timeout:60];'
        'way[highway][highway!~"^(motorway|trunk|motorway_link|trunk_link|construction'
        '|proposed|raceway|bus_guideway|escape)$"](22.544000,114.048000,22.556000,114.068000);'
        'out geom tags;'
    )


# ---------- parse_response ----------

def test_parse_response_filters_and_sorts():
    data = {"elements": [
        {"type": "node", "id": 99, "lat": 1.0, "lon": 2.0},  # 非 way：忽略
        _way(2, [(1.0, 2.0), (1.001, 2.001)], {"highway": "footway", "foot": "no"}),
        _way(1, [(3.0, 4.0), (3.001, 4.001)],
             {"highway": "path", "name": "栈道", "sac_scale": "hiking"}),
        _way(3, [(5.0, 6.0)], {"highway": "path"}),  # < 2 点：丢弃
        _way(4, [(7.0, 8.0), (7.001, 8.001)], {"highway": "track", "foot": "private"}),
        _way(5, [(7.0, 8.0), (7.001, 8.001)], {"highway": "track", "foot": "use_sidepath"}),
        _way(6, [(1.0, 1.0), (1.001, 1.001)], {"highway": "path", "via_ferrata": "yes"}),
        _way(8, [(1.0, 1.0), (1.001, 1.001)], {"highway": "track", "foot": "yes"}),  # foot=yes 保留
    ]}
    ways = parse_response(data)
    assert [w.id for w in ways] == [1, 6, 8]  # id 升序
    w1 = ways[0]
    assert w1.source == "osm" and w1.source_id == "1"
    assert w1.points == ((3.0, 4.0), (3.001, 4.001))  # (lat, lon) 元组
    assert w1.highway == "path" and w1.name == "栈道"
    assert w1.sac_scale == "hiking" and w1.via_ferrata is False
    assert ways[1].via_ferrata is True and ways[1].sac_scale is None


def test_parse_response_empty_and_garbage():
    assert parse_response({}) == []
    assert parse_response({"elements": []}) == []
    assert parse_response({"elements": [{"type": "way"}, {"type": "way", "id": 1}]}) == []


# ---------- fetch_ways ----------

async def test_fetch_ways_success_form_body_and_ua():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_ok_body())

    client = OverpassClient([URL1], "ganluluo-test/0.1", contact="ops@example.org",
                            transport=httpx.MockTransport(handler), sleep=_sleep_recorder([]))
    ways = await client.fetch_ways(BBOX)
    assert len(ways) == 1 and ways[0].id == 7 and ways[0].points[0] == (22.545, 114.05)
    assert len(calls) == 1
    req = calls[0]
    assert req.method == "POST" and req.url.path == "/api/interpreter"
    assert req.headers["User-Agent"] == "ganluluo-test/0.1 (contact: ops@example.org)"
    assert "application/x-www-form-urlencoded" in req.headers["Content-Type"]
    body = req.read().decode()
    assert body.startswith("data=")
    assert parse_qs(body)["data"] == [build_query(*BBOX)]  # 表单字段 data=<query>


async def test_fetch_ways_ua_without_contact():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"elements": []})

    client = OverpassClient([URL1], "ganluluo-test/0.1",
                            transport=httpx.MockTransport(handler), sleep=_sleep_recorder([]))
    assert await client.fetch_ways(BBOX) == []
    assert calls[0].headers["User-Agent"] == "ganluluo-test/0.1"


async def test_fetch_ways_fails_over_to_next_mirror_on_429():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "8.8.8.8":
            return httpx.Response(429)
        return httpx.Response(200, json=_ok_body())

    client = OverpassClient([URL1, URL2], "ua/0", transport=httpx.MockTransport(handler),
                            sleep=_sleep_recorder([]))
    ways = await client.fetch_ways(BBOX)
    assert len(ways) == 1
    assert seen == ["8.8.8.8", "9.9.9.9"]  # 换镜像且未退避


async def test_fetch_ways_fails_over_on_timeout():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "8.8.8.8":
            raise httpx.ConnectTimeout("timed out", request=request)
        return httpx.Response(200, json=_ok_body())

    client = OverpassClient([URL1, URL2], "ua/0", transport=httpx.MockTransport(handler),
                            sleep=_sleep_recorder([]))
    assert len(await client.fetch_ways(BBOX)) == 1
    assert seen == ["8.8.8.8", "9.9.9.9"]


async def test_fetch_ways_fails_over_on_error_remark():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "8.8.8.8":
            return httpx.Response(200, json={
                "remark": "runtime error: Query timed out in either async or callback mode",
                "elements": []})
        return httpx.Response(200, json=_ok_body())

    client = OverpassClient([URL1, URL2], "ua/0", transport=httpx.MockTransport(handler),
                            sleep=_sleep_recorder([]))
    assert len(await client.fetch_ways(BBOX)) == 1
    assert seen == ["8.8.8.8", "9.9.9.9"]


async def test_fetch_ways_fails_over_on_out_of_memory_remark(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.assistant.roadnet.overpass._REMARK_FAIL", ("memory",))
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "8.8.8.8":
            return httpx.Response(200, json={"remark": "The data is out of memory.", "elements": [1]})
        return httpx.Response(200, json=_ok_body())

    client = OverpassClient([URL1, URL2], "ua/0", transport=httpx.MockTransport(handler),
                            sleep=_sleep_recorder([]))
    assert len(await client.fetch_ways(BBOX)) == 1
    assert seen == ["8.8.8.8", "9.9.9.9"]


async def test_fetch_ways_fails_over_on_oversized_body(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.assistant.roadnet.overpass.MAX_BODY_BYTES", 8)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "8.8.8.8":
            return httpx.Response(200, json=_ok_body())  # 正常响应，但超 monkeypatch 的上限
        return httpx.Response(200, text="{}")  # 2 字节：未超限 → 成功返回空列表

    client = OverpassClient([URL1, URL2], "ua/0", transport=httpx.MockTransport(handler),
                            sleep=_sleep_recorder([]))
    assert await client.fetch_ways(BBOX) == []
    assert seen == ["8.8.8.8", "9.9.9.9"]
    assert MAX_BODY_BYTES == 64 * 1024 * 1024  # 常量本身未被修改


async def test_fetch_ways_all_mirrors_exhausted_raises_with_summary():
    seen: list[str] = []
    slept: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(503)

    client = OverpassClient([URL1, URL2], "ua/0", transport=httpx.MockTransport(handler),
                            backoff_s=(1.0, 2.0, 4.0), sleep=_sleep_recorder(slept))
    with pytest.raises(RoadNetUnavailable) as ei:
        await client.fetch_ways(BBOX)
    assert ei.value.summary
    assert "8.8.8.8" in ei.value.summary and "9.9.9.9" in ei.value.summary
    assert "503" in ei.value.summary
    assert slept == [1.0, 2.0, 4.0]  # 每轮全败后退避一轮
    assert len(seen) == 8  # 2 镜像 × (1 + 3 轮重试)


async def test_fetch_ways_http_400_is_immediate_failure():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(400, json={"error": "parse error"})

    client = OverpassClient([URL1, URL2], "ua/0", transport=httpx.MockTransport(handler),
                            backoff_s=(1.0, 2.0, 4.0), sleep=_sleep_recorder([]))
    with pytest.raises(RoadNetUnavailable) as ei:
        await client.fetch_ways(BBOX)
    assert "400" in ei.value.summary
    assert seen == ["8.8.8.8"]  # 查询本身有误：不换镜像、不重试


async def test_fetch_ways_all_non_json_200_bodies_are_mirror_failures():
    seen: list[str] = []
    slept: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(200, text="<html>gateway</html>")

    client = OverpassClient([URL1], "ua/0", transport=httpx.MockTransport(handler),
                            backoff_s=(0.5,), sleep=_sleep_recorder(slept))
    with pytest.raises(RoadNetUnavailable):
        await client.fetch_ways(BBOX)
    assert slept == [0.5]


# ---------- 请求前安全防护 / httpx 参数 ----------

@pytest.mark.parametrize("url", ["http://10.0.0.1/api/interpreter", "http://127.0.0.1:9876/api/interpreter"])
async def test_fetch_ways_rejects_private_url_before_any_request(url: str):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)  # pragma: no cover - 到这里即为缺陷
        return httpx.Response(200, json={"elements": []})

    client = OverpassClient([url], "ua/0", transport=httpx.MockTransport(handler),
                            sleep=_sleep_recorder([]))
    with pytest.raises(ValueError):
        await client.fetch_ways(BBOX)
    assert calls == []  # 请求从未发出


async def test_client_wires_httpx_params(monkeypatch: pytest.MonkeyPatch):
    import app.assistant.roadnet.overpass as ov

    captured: dict = {}
    real_client = httpx.AsyncClient

    def spy(**kwargs: object) -> httpx.AsyncClient:
        captured.update(kwargs)
        kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(200, json={"elements": []}))
        return real_client(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ov.httpx, "AsyncClient", spy)
    client = OverpassClient([URL1], "ua/0", sleep=_sleep_recorder([]))
    await client.fetch_ways(BBOX)
    assert captured["trust_env"] is False  # 实测系统代理会把可用镜像拖到 504：默认直连
    assert captured["timeout"] == 90.0
    assert captured["headers"] == {"User-Agent": "ua/0"}
