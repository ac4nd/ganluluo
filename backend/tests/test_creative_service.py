"""形状路线服务：几何/名称检索、origin 过滤、排序去重封顶、卡片形状、生成落库与 payload。

路网拟合走合成网格 NetworkGraph（load_network 打桩，离线无网络）；阈值动态计算，
不与拟合引擎的参数调优耦合。
"""
import math

import pytest

from app.assistant import creative_service
from app.assistant.gcj02 import gcj02_to_wgs84, wgs84_to_gcj02
from app.assistant.shapefit.similarity import shape_similarity
from app.assistant.shapes import build_shape
from app.assistant.tools import search_routes_for
from app.models.creative import CreativeRoute
from app.models.route import Route
from app.models.user import User

from .test_shapefit_fit import START, grid_graph

CENTER = (31.0, 121.0)

# display_payload 的客户端契约键集（SSE creative 事件与 API 同形）
PAYLOAD_KEYS = {
    "id", "shape", "shape_label", "radius_m", "rotation_deg", "similarity", "fit_ratio",
    "loop_km", "access_km", "total_km", "connector_km", "detour_ratio",
    "anchors_total", "anchors_dropped", "has_climb", "warnings", "center",
    "bounds", "coords", "outline", "segments",
}


def shape_track(shape: str, center=CENTER, r_deg=0.01) -> list[dict]:
    """单位形状轮廓 → 以 center 为中心的真实尺度轨迹点（track_points JSON 形状）。"""
    return [{"lat": center[0] + y * r_deg, "lon": center[1] + x * r_deg}
            for x, y in build_shape(shape)]


def canned_result(shape: str = "heart", center=CENTER, d=0.008) -> dict:
    """ShapeFit.to_dict() 同形的合成结果（API/流程测试打桩 generate 用，WGS-84）。"""
    ring = [[center[0] + d * math.cos(2 * math.pi * i / 8),
             center[1] + d * math.sin(2 * math.pi * i / 8)] for i in range(8)]
    ring.append(list(ring[0]))  # 闭合
    segment = {"kind": "road", "points": ring, "km": 4.2, "climb": False,
               "labels": ["滨河步道"], "climb_notes": []}
    return {
        "shape": shape, "radius_m": 800.0, "rotation_deg": 30.0, "start_mode": "center",
        "segments": [segment], "outline": ring, "start": list(center),
        "loop_km": 4.2, "access_km": 0.3, "total_km": 4.5, "similarity": 0.82,
        "detour_ratio": 1.1, "connector_km": 0.0, "anchors_total": 12,
        "anchors_dropped": 0, "has_climb": False, "climb_segments": 0,
        "warnings": [], "center": list(center),
        "bounds": [center[0] - d, center[1] - d, center[0] + d, center[1] + d],
    }


def perturbed_heart(center=CENTER, r_deg=0.01) -> list[dict]:
    """精确心形 + 少量扰动：相似度略低于精确心形（排序断言用）。"""
    pts = shape_track("heart", center, r_deg)
    lat, lon = pts[5]["lat"], pts[5]["lon"]
    pts[5] = {"lat": lat + 0.0015, "lon": lon + 0.002}
    return pts


async def make_route(db, name: str, *, track_points=None, start=None, **kw) -> Route:
    """已发布测试路线（缺省字段与 Route 列默认一致）。"""
    route = Route(name=name, region="测试区", sport="hiking", distance_km=5.0, **kw)
    if track_points is not None:
        route.track_points = track_points
    if start is not None:
        route.start_lat, route.start_lon = start
    db.add(route)
    await db.commit()
    return route


async def make_user(db, email: str) -> User:
    user = User(email=email, nickname="creative", password_hash="x")
    db.add(user)
    await db.commit()
    return user


async def generate_on_grid(db, monkeypatch, shape="heart", origin=START, radius_m=800.0):
    """load_network 打桩为合成网格路网后走真实 generate（断言 1.6× 半径取网）。"""
    graph = grid_graph(50, 50.0)
    seen_radius: list[float] = []

    async def fake_load_network(session, lat, lon, radius_m_arg, **kwargs):
        seen_radius.append(radius_m_arg)
        return graph

    monkeypatch.setattr(creative_service, "load_network", fake_load_network)
    user = await make_user(db, "gen@b.com")
    row = await creative_service.generate(db, user, shape, origin, radius_m=radius_m)
    assert seen_radius == [pytest.approx(radius_m * 1.6)]
    return row


# ---------- find_shape_routes ----------


async def test_find_by_track_similarity_and_name(db):
    heart = await make_route(db, "徽杭爱心段", track_points=shape_track("heart"))
    circle = await make_route(db, "圆形环线", track_points=shape_track("circle"))
    named = await make_route(db, "爱心古道")
    strict_miss = await make_route(db, "环形栈道")  # 宽泛"环形"不得命中 circle 严格模式
    # 阈值动态取：高于"圆形 vs 心形"的相似度，保证引擎调参不破坏断言
    sim_circle = shape_similarity([(p["lat"], p["lon"]) for p in circle.track_points],
                                  build_shape("heart"))
    matches = await creative_service.find_shape_routes(db, "heart",
                                                       min_similarity=sim_circle + 0.01)
    by_id = {m.route.id: m for m in matches}
    assert heart.id in by_id and by_id[heart.id].basis == "track"
    assert by_id[heart.id].similarity is not None and by_id[heart.id].similarity > sim_circle
    assert named.id in by_id and by_id[named.id].basis == "name"
    assert by_id[named.id].similarity is None
    assert circle.id not in by_id and strict_miss.id not in by_id


async def test_find_min_similarity_filters(db):
    heart = await make_route(db, "普通名", track_points=shape_track("heart"))
    named = await make_route(db, "爱心古道")
    # 门限高于一切几何相似度 → 只剩名称命中
    matches = await creative_service.find_shape_routes(db, "heart", min_similarity=1.01)
    assert [(m.route.id, m.basis) for m in matches] == [(named.id, "name")]
    # 常规门限 → 几何命中回归
    matches = await creative_service.find_shape_routes(db, "heart", min_similarity=0.5)
    assert [m.route.id for m in matches if m.basis == "track"] == [heart.id]
    assert named.id in {m.route.id for m in matches}


async def test_origin_filter_near_far_unknown(db):
    near = await make_route(db, "爱心近线", track_points=shape_track("heart"))
    far = await make_route(db, "爱心远线", track_points=shape_track("heart", center=(40.0, 110.0)))
    start_near = await make_route(db, "爱心步道", start=(31.08, 121.08))  # 仅起点坐标
    unknown = await make_route(db, "爱心秘境")  # 无任何坐标

    matches = await creative_service.find_shape_routes(db, "heart", origin=CENTER, radius_km=50)
    ids = {m.route.id for m in matches}
    assert near.id in ids and start_near.id in ids
    assert far.id not in ids and unknown.id not in ids

    # 不带 origin：位置未知的名称命中也返回，远处的几何命中也返回
    all_ids = {m.route.id for m in await creative_service.find_shape_routes(db, "heart")}
    assert unknown.id in all_ids and far.id in all_ids


async def test_order_similarity_desc_then_names(db):
    good = await make_route(db, "爱心精确", track_points=shape_track("heart"))
    noisy = await make_route(db, "爱心扰动", track_points=perturbed_heart())
    matches = await creative_service.find_shape_routes(db, "heart", min_similarity=0.05)
    track_matches = [m for m in matches if m.basis == "track"]
    assert [m.route.id for m in track_matches] == [good.id, noisy.id]
    assert track_matches[0].similarity >= track_matches[1].similarity


async def test_order_dedupe_and_cap(db):
    exact = await make_route(db, "普通名A", track_points=shape_track("heart"))
    both = await make_route(db, "爱心双命中", track_points=shape_track("heart"))
    for i in range(12):
        await make_route(db, f"爱心古道{i:02d}")
    matches = await creative_service.find_shape_routes(db, "heart")
    assert len(matches) == creative_service.MATCH_CAP == 10
    # 几何命中在前（相似度降序、平局按 id），名称命中垫底
    assert {m.route.id for m in matches[:2]} == {exact.id, both.id}
    assert all(m.basis == "track" for m in matches[:2])
    assert matches[2].basis == "name"
    # 双命中按 id 去重，保留 track 基准
    dupes = [m for m in matches if m.route.id == both.id]
    assert len(dupes) == 1 and dupes[0].basis == "track"


async def test_find_unpublished_excluded(db):
    await make_route(db, "爱心草稿", status="draft", track_points=shape_track("heart"))
    assert await creative_service.find_shape_routes(db, "heart") == []


# ---------- route_cards ----------


async def test_route_cards_shape_matches_search_routes_for(db):
    user = await make_user(db, "cards@b.com")
    route = await make_route(db, "爱心古道")
    search_cards = await search_routes_for(db, user)
    assert search_cards  # 前置：检索卡非空，形状契约可比
    name_card = creative_service.route_cards(
        [creative_service.ShapeRouteMatch(route=route, similarity=None, basis="name")])[0]
    track_card = creative_service.route_cards(
        [creative_service.ShapeRouteMatch(route=route, similarity=0.8234, basis="track")])[0]
    assert list(name_card) == list(search_cards[0])
    assert name_card["match"] is None  # 前端对 null 隐藏匹配度徽标
    assert track_card["match"] == 82
    for key, value in track_card.items():
        if key != "match":
            assert value == search_cards[0][key]


# ---------- generate + display_payload + summary_text ----------


async def test_generate_persists_row(db, monkeypatch):
    row = await generate_on_grid(db, monkeypatch)
    assert row.id is not None and row.user_id is not None
    assert row.shape == "heart" and row.result["shape"] == "heart"
    assert 0.5 <= row.similarity <= 1.0  # 引擎质量门：低质量结果不会返回
    assert row.loop_km > 0 and row.total_km >= row.loop_km
    # radius_m = 实际放置半径（引擎在请求半径的 0.8×–1.33× 间搜索并偏好请求值）
    assert row.radius_m in {800.0 * s for s in (1.0, 0.8, 1.33)}
    fetched = await db.get(CreativeRoute, row.id)
    assert fetched is not None and fetched.result["shape"] == "heart"
    assert fetched.warnings == list(fetched.result["warnings"])


async def test_display_payload_converts_gcj02_and_roundtrips(db, monkeypatch):
    row = await generate_on_grid(db, monkeypatch)
    payload = creative_service.display_payload(row, row_id=row.id)
    assert set(payload) == PAYLOAD_KEYS
    assert payload["id"] == row.id
    assert payload["coords"] == "gcj02"
    assert payload["shape"] == "heart" and payload["shape_label"] == "爱心"
    # 所有点均转 GCJ-02：与 WGS-84 原值经正算一致、反算回原值（往返 < 1e-6°）
    center_wgs = tuple(row.result["center"])
    assert payload["center"][0] == pytest.approx(wgs84_to_gcj02(*center_wgs)[0], abs=1e-9)
    back = gcj02_to_wgs84(*payload["center"])
    assert back[0] == pytest.approx(center_wgs[0], abs=1e-6)
    assert back[1] == pytest.approx(center_wgs[1], abs=1e-6)
    for point in payload["outline"]:
        w = gcj02_to_wgs84(*point)
        assert any(w[0] == pytest.approx(o[0], abs=1e-6) and w[1] == pytest.approx(o[1], abs=1e-6)
                   for o in row.result["outline"])
    seg = payload["segments"][0]
    assert set(seg) == {"kind", "points", "km", "climb", "labels"}
    assert seg["kind"] in ("road", "track", "access", "connector")
    min_lat, min_lon, max_lat, max_lon = payload["bounds"]
    assert min_lat <= max_lat and min_lon <= max_lon
    assert payload["warnings"] == row.warnings


async def test_display_payload_accepts_shapefit(db, monkeypatch):
    from app.assistant.shapefit.fit import fit_shape_by_name

    graph = grid_graph(50, 50.0)
    fit = fit_shape_by_name("circle", graph, START, radius_m=500.0)
    payload = creative_service.display_payload(fit, row_id=7)
    assert payload["id"] == 7 and payload["shape"] == "circle"
    assert set(payload) == PAYLOAD_KEYS


def test_summary_text_composition():
    payload = {
        "shape_label": "爱心", "similarity": 0.8234, "total_km": 5.24,
        "has_climb": True, "warnings": ["2 处无法沿路网连通，已用直线连接（不可直接通行）"],
    }
    text = creative_service.summary_text(payload)
    assert text.startswith("在附近路网中规划出一条爱心路线：约 5.2 km，与目标形状相似度 82%，全程沿路网可走。")
    assert "含需要攀爬的路段，注意安全。" in text
    assert "\n2 处无法沿路网连通" in text
    # 无攀爬无告警 → 单句
    plain = creative_service.summary_text({"shape_label": "圆形", "similarity": 0.9,
                                           "total_km": 2.0, "has_climb": False,
                                           "warnings": []})
    assert plain == "在附近路网中规划出一条圆形路线：约 2.0 km，与目标形状相似度 90%，全程沿路网可走。"


def test_shape_track_helper_sanity():
    pts = shape_track("heart")
    assert len(pts) >= 3 and math.isclose(pts[0]["lat"], pts[-1]["lat"], abs_tol=1e-12)
