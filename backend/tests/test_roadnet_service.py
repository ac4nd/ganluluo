"""load_network：bbox 量化、内存/磁盘缓存、库内轨迹并入、默认客户端按设置装配。"""
import json
import math
from urllib.parse import parse_qs

import httpx
import pytest

from app.assistant.roadnet import load_network
from app.assistant.roadnet.overpass import OverpassClient, build_query
from app.assistant.roadnet.service import _memory_clear, bbox_for, cache_key
from app.assistant.shapefit.graph import NetworkGraph
from app.core.config import Settings
from app.models.route import Route

URL = "https://8.8.8.8/api/interpreter"


@pytest.fixture(autouse=True)
def _clean_memory_cache():
    _memory_clear()
    yield
    _memory_clear()


async def _nosleep(_seconds: float) -> None:
    return None


def _way(id_: int, pts: list[tuple[float, float]], tags: dict) -> dict:
    return {"type": "way", "id": id_, "tags": tags,
            "geometry": [{"lat": la, "lon": lo} for la, lo in pts]}


def _client(elements: list[dict], calls: list[httpx.Request] | None = None) -> OverpassClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        return httpx.Response(200, json={"elements": elements})

    return OverpassClient([URL], "ua/0", transport=httpx.MockTransport(handler), sleep=_nosleep)


def _route(**kw: object) -> Route:
    base: dict = {"name": "库内轨迹", "region": "r", "sport": "hiking", "difficulty": 1,
                  "distance_km": 1.0, "climb_m": 0, "clarity": "low"}
    base.update(kw)
    return Route(**base)  # type: ignore[arg-type]


def _track(pts: tuple[tuple[float, float], ...]) -> list[dict]:
    return [{"lat": la, "lon": lo, "ele": 100.0} for la, lo in pts]


def _track_edge_count(graph: NetworkGraph) -> int:
    return sum(1 for e in graph.edges if e.source == "track")


# ---------- bbox 量化与缓存键 ----------

def test_bbox_expands_and_quantizes_outward():
    lat, lon, radius = 22.5455, 114.058, 800.0
    r = radius * 1.25
    dlat = r * 180.0 / (math.pi * 6371008.8)
    dlon = r * 180.0 / (math.pi * 6371008.8 * math.cos(math.radians(lat)))
    s, w, n, e = bbox_for(lat, lon, radius)
    for got, raw in ((s, lat - dlat), (w, lon - dlon)):  # 向下取整的一侧：不超出 raw
        assert got <= raw and raw - got < 0.002 + 1e-9
    for got, raw in ((n, lat + dlat), (e, lon + dlon)):  # 向上取整的一侧：覆盖 raw
        assert got >= raw and got - raw < 0.002 + 1e-9
    for v in (s, w, n, e):
        assert abs(v / 0.002 - round(v / 0.002)) < 1e-6
    assert s < lat < n and w < lon < e


def test_nearby_requests_share_cache_key():
    b1 = bbox_for(22.5455, 114.058, 800)
    b2 = bbox_for(22.5458, 114.0582, 780)  # 同一 0.002° 网格内
    assert b1 == b2
    assert cache_key(b1) == cache_key(b2)
    assert cache_key(b1) == cache_key(bbox_for(22.5455, 114.058, 800.0))  # bbox 相同 → 键相同
    far = bbox_for(30.12, 118.82, 800)
    assert cache_key(far) != cache_key(b1)
    assert len(cache_key(b1)) == 16  # sha256[:16]


# ---------- 内存缓存 ----------

async def test_memory_cache_hit_skips_client_and_disk(db, tmp_path):
    calls: list[httpx.Request] = []
    osm = [_way(1, [(22.0, 114.0), (22.001, 114.001)], {"highway": "path"})]
    g1 = await load_network(db, 22.0, 114.0, 500, client=_client(osm, calls), cache_dir=tmp_path)
    assert len(calls) == 1
    body = calls[0].read().decode()
    bbox = bbox_for(22.0, 114.0, 500)
    assert parse_qs(body)["data"] == [build_query(*bbox)]  # 发出的查询用量化后的 bbox
    # 内存命中：换一个不存在的磁盘目录 + 会失败的客户端，仍不得发起任何请求/读盘
    def fail_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise AssertionError("内存命中却发起了请求")

    client2 = OverpassClient([URL], "ua/0", transport=httpx.MockTransport(fail_handler), sleep=_nosleep)
    g2 = await load_network(db, 22.0, 114.0, 500, client=client2, cache_dir=tmp_path / "unused")
    assert len(calls) == 1
    assert [(e.u, e.v) for e in g1.edges] == [(e.u, e.v) for e in g2.edges]


# ---------- 磁盘缓存 ----------

async def test_disk_cache_round_trip_corrupt_and_version_miss(db, tmp_path):
    cache = tmp_path / "roadnet"
    calls: list[httpx.Request] = []
    osm = [_way(1, [(22.0, 114.0), (22.001, 114.001)], {"highway": "path"})]
    key = cache_key(bbox_for(22.0, 114.0, 500))

    await load_network(db, 22.0, 114.0, 500, client=_client(osm, calls), cache_dir=cache)
    assert len(calls) == 1
    assert list(cache.iterdir()) == [cache / f"{key}.json"]  # 原子写：无 .tmp 残留
    payload = json.loads((cache / f"{key}.json").read_text(encoding="utf-8"))
    assert payload["version"] == 1 and "fetched_at" in payload
    assert payload["ways"][0]["id"] == 1

    _memory_clear()  # 只走磁盘
    g2 = await load_network(db, 22.0, 114.0, 500, client=_client(osm, calls), cache_dir=cache)
    assert len(calls) == 1  # 磁盘命中：不再请求
    assert len(g2.edges) == 1

    (cache / f"{key}.json").write_text("{corrupt", encoding="utf-8")  # 坏文件 → 未命中
    await load_network(db, 22.0, 114.0, 500, client=_client(osm, calls), cache_dir=cache)
    assert len(calls) == 2

    payload = json.loads((cache / f"{key}.json").read_text(encoding="utf-8"))
    payload["version"] = 2  # 版本不符 → 未命中
    (cache / f"{key}.json").write_text(json.dumps(payload), encoding="utf-8")
    _memory_clear()
    await load_network(db, 22.0, 114.0, 500, client=_client(osm, calls), cache_dir=cache)
    assert len(calls) == 3


# ---------- 默认客户端按设置装配 ----------

async def test_default_client_wired_from_settings(monkeypatch, db, tmp_path):
    import app.assistant.roadnet.overpass as ov
    import app.assistant.roadnet.service as svc

    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"elements": [
            _way(1, [(22.0, 114.0), (22.001, 114.001)], {"highway": "path"})]})

    captured: dict = {}
    real_client = httpx.AsyncClient

    def spy(**kwargs: object) -> httpx.AsyncClient:
        captured.update(kwargs)
        kwargs["transport"] = httpx.MockTransport(handler)  # 拦截真实网络
        return real_client(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ov.httpx, "AsyncClient", spy)
    stub = Settings(overpass_urls=f"{URL},https://9.9.9.9/api/interpreter",
                    overpass_user_agent="ua-test", overpass_contact="ops@example.org",
                    overpass_trust_env=True, roadnet_cache_dir=str(tmp_path))
    monkeypatch.setattr(svc, "get_settings", lambda: stub)
    graph = await load_network(db, 22.0, 114.0, 500)
    assert captured["trust_env"] is True  # trust_env 从设置透传（默认 False）
    assert captured["timeout"] == 90.0
    assert calls[0].headers["User-Agent"] == "ua-test (contact: ops@example.org)"
    assert len(graph.edges) == 1


# ---------- 库内轨迹并入 ----------

async def test_published_track_in_bbox_becomes_track_edges(db, tmp_path):
    route = _route(status="published", track_points=_track(((22.0, 114.0), (22.001, 114.001))))
    db.add(route)
    await db.commit()
    graph = await load_network(db, 22.0, 114.0, 500, client=_client([]), cache_dir=tmp_path)
    assert len(graph.edges) == 1
    e = graph.edges[0]
    assert (e.source, e.highway, e.source_id) == ("track", "track_db", str(route.id))
    assert e.name == "库内轨迹" and e.via_ferrata is False


async def test_unpublished_or_empty_or_outside_routes_excluded(db, tmp_path):
    db.add(_route(status="draft", track_points=_track(((22.0, 114.0), (22.001, 114.001)))))  # 未发布
    db.add(_route(status="published", track_points=None))  # 无坐标
    db.add(_route(status="published",
                  track_points=_track(((30.0, 118.0), (30.001, 118.001)))))  # bbox 外
    await db.commit()
    graph = await load_network(db, 22.0, 114.0, 500, client=_client([]), cache_dir=tmp_path)
    assert graph.edges == []
    assert graph.nodes == {}


async def test_track_with_any_point_in_bbox_is_included(db, tmp_path):
    db.add(_route(status="published", track_points=_track(
        ((30.0, 118.0), (22.0005, 114.0), (31.0, 119.0)))))  # 仅中间点在 bbox 内
    await db.commit()
    graph = await load_network(db, 22.0, 114.0, 500, client=_client([]), cache_dir=tmp_path)
    assert _track_edge_count(graph) == 2  # 长轨迹一端入框即整条并入（3 点 → 2 边）


async def test_climb_hint_text_sets_via_ferrata(db, tmp_path):
    db.add(_route(name="手脚并用线", status="published",
                  warning="垭口段手脚并用，需结组保护", track_points=_track(((22.0, 114.0), (22.001, 114.001)))))
    db.add(_route(name="攀岩线", status="published", terrain=["攀岩", "碎石"],
                  track_points=_track(((22.002, 114.002), (22.003, 114.003)))))
    db.add(_route(name="平路线", status="published", warning="注意防滑", terrain=["土路"],
                  track_points=_track(((22.004, 114.004), (22.005, 114.005)))))
    await db.commit()
    graph = await load_network(db, 22.0, 114.0, 500, client=_client([]), cache_dir=tmp_path)
    by_name = {e.name: e for e in graph.edges}
    assert by_name["手脚并用线"].via_ferrata is True
    assert by_name["攀岩线"].via_ferrata is True
    assert by_name["平路线"].via_ferrata is False


async def test_track_joins_osm_way_at_identical_coords(db, tmp_path):
    db.add(_route(status="published", track_points=_track(((22.0, 114.0), (22.001, 114.001)))))
    await db.commit()
    osm = [_way(1, [(22.001, 114.001), (22.002, 114.002)], {"highway": "footway"})]
    graph = await load_network(db, 22.0, 114.0, 500, client=_client(osm), cache_dir=tmp_path)
    assert len(graph.nodes) == 3 and len(graph.edges) == 2  # 重合坐标共享同一节点
    e_osm, e_track = graph.edges  # ways 按 (source, id) 排序：osm 在前
    assert e_osm.u in (e_track.u, e_track.v)  # 轨迹终点 = 路网节点 → 自然连通


# ---------- scripts/fetch_roadnet.py（不触网） ----------

def test_fetch_roadnet_cli_parses_args():
    from scripts.fetch_roadnet import build_parser

    args = build_parser().parse_args(["--lat", "22.5455", "--lon", "114.058", "--radius", "800"])
    assert (args.lat, args.lon, args.radius) == (22.5455, 114.058, 800.0)
    defaults = build_parser().parse_args(["--lat", "30.0", "--lon", "118.0"])
    assert defaults.radius == 800.0


def test_fetch_roadnet_format_stats():
    from app.assistant.roadnet.builder import build_graph
    from app.assistant.roadnet.overpass import RawWay
    from scripts.fetch_roadnet import format_stats
    graph = build_graph([
        RawWay(source="osm", source_id="1", highway="path", name=None, sac_scale=None,
               via_ferrata=False, points=((0.0, 0.0), (0.001, 0.0)), id=1),
        RawWay(source="track", source_id="9", highway="track_db", name="库内", sac_scale=None,
               via_ferrata=False, points=((0.001, 0.0), (0.002, 0.0)), id=0),
    ])
    text = format_stats(graph)
    assert "nodes: 3" in text and "edges: 2" in text
    assert "osm" in text and "track" in text and "total_km" in text
