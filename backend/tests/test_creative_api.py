"""形状轨迹 API：POST /assistant/creative 与 GET /assistant/creative/{id}。

引擎经 generate 打桩（不触网）；错误映射、参数校验、归属与鉴权逐项覆盖。
"""
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.assistant import creative_service
from app.assistant.gcj02 import wgs84_to_gcj02
from app.assistant.roadnet.overpass import RoadNetUnavailable
from app.assistant.shapefit.fit import ShapeFitError
from app.core.db import get_session
from app.main import create_app
from app.models.creative import CreativeRoute
from app.models.user import User

from .test_auth_login import register_and_login
from .test_creative_service import CENTER, PAYLOAD_KEYS, canned_result

ORIGIN = {"origin_lat": CENTER[0], "origin_lon": CENTER[1]}


@pytest_asyncio.fixture
async def api(db):
    """(app, client)：db 会话已覆盖；generate 各测试自行打桩。"""
    app = create_app()

    async def override():
        yield db

    app.dependency_overrides[get_session] = override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield app, c


async def user_id_by_email(db, email: str) -> int:
    row = (await db.execute(select(User).where(User.email == email))).scalar_one()
    return int(row.id)


def install_fake_generate(monkeypatch, *, exc: Exception | None = None):
    """generate 打桩：返回含 result JSON 的落库行（exc 给定时改为抛错）。"""
    calls: list[dict] = []

    async def fake_generate(session, user, shape, origin, *, radius_m=800.0,
                            start_mode="center"):
        calls.append({"shape": shape, "origin": origin, "radius_m": radius_m,
                      "start_mode": start_mode})
        if exc is not None:
            raise exc
        row = CreativeRoute(
            user_id=user.id, shape=shape, origin_lat=origin[0], origin_lon=origin[1],
            radius_m=radius_m, similarity=0.82, loop_km=4.2, access_km=0.3, total_km=4.5,
            connector_km=0.0, has_climb=False, warnings=[], result=canned_result(shape))
        session.add(row)
        await session.commit()
        return row

    monkeypatch.setattr(creative_service, "generate", fake_generate)
    return calls


async def test_creative_route_model_crud(db):
    """模型/迁移冒烟：建行 → 读回 → 改 → 删（Base.metadata 含 creative_routes）。"""
    user = User(email="crud@b.com", nickname="c", password_hash="x")
    db.add(user)
    await db.commit()
    row = CreativeRoute(user_id=user.id, shape="star", origin_lat=1.5, origin_lon=2.5,
                        radius_m=640.0, similarity=0.9, loop_km=3.2, access_km=0.4,
                        total_km=3.6, connector_km=0.0, has_climb=True,
                        warnings=["路网较稀疏"], result={"shape": "star"})
    db.add(row)
    await db.commit()
    fetched = await db.get(CreativeRoute, row.id)
    assert fetched is not None
    assert fetched.shape == "star" and fetched.has_climb is True
    assert fetched.warnings == ["路网较稀疏"] and fetched.result == {"shape": "star"}
    assert fetched.created_at is not None
    await db.delete(fetched)
    await db.commit()
    assert await db.get(CreativeRoute, row.id) is None


async def test_post_creative_201_payload(api, db, monkeypatch):
    _app, client = api
    calls = install_fake_generate(monkeypatch)
    tokens = await register_and_login(client, email="post@b.com")
    r = await client.post("/assistant/creative",
                          json={"shape": "heart", **ORIGIN},
                          headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert r.status_code == 201
    payload = r.json()
    assert set(payload) == PAYLOAD_KEYS
    assert payload["coords"] == "gcj02" and payload["shape_label"] == "爱心"
    assert payload["shape"] == "heart" and payload["id"] > 0
    # radius_km 默认 0.6 → 600 m（首选半径）；start_mode 默认 center；origin 原样（wgs84）
    assert calls[0]["radius_m"] == pytest.approx(600.0)
    assert calls[0]["start_mode"] == "center"
    assert calls[0]["origin"] == pytest.approx([CENTER[0], CENTER[1]])
    # 中心点已是 GCJ-02
    assert payload["center"][0] == pytest.approx(wgs84_to_gcj02(*CENTER)[0], abs=1e-9)


async def test_post_creative_gcj02_converted(api, db, monkeypatch):
    _app, client = api
    calls = install_fake_generate(monkeypatch)
    tokens = await register_and_login(client, email="gcj@b.com")
    glat, glon = wgs84_to_gcj02(*CENTER)
    r = await client.post("/assistant/creative",
                          json={"shape": "heart", "origin_lat": glat, "origin_lon": glon,
                                "coords": "gcj02"},
                          headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert r.status_code == 201
    assert calls[0]["origin"][0] == pytest.approx(CENTER[0], abs=1e-6)
    assert calls[0]["origin"][1] == pytest.approx(CENTER[1], abs=1e-6)


async def test_post_creative_validation_422(api, db, monkeypatch):
    _app, client = api
    calls = install_fake_generate(monkeypatch)
    tokens = await register_and_login(client, email="bad@b.com")
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    bad_bodies = [
        {"shape": "spiral", **ORIGIN},  # 非法形状
        {"shape": "heart", **ORIGIN, "radius_km": 0.1},  # 低于 0.2
        {"shape": "heart", **ORIGIN, "radius_km": 3.5},  # 高于 3.0
        {"shape": "heart", "origin_lat": 91.0, "origin_lon": 0.0},  # 纬度越界
        {"shape": "heart", **ORIGIN, "start_mode": "middle"},  # 非法 start_mode
    ]
    for body in bad_bodies:
        r = await client.post("/assistant/creative", json=body, headers=headers)
        assert r.status_code == 422, body
    assert calls == []  # 校验失败不触引擎


async def test_post_creative_error_mapping(api, db, monkeypatch):
    _app, client = api
    headers_list = []
    for email in ("e1@b.com", "e2@b.com", "e3@b.com"):
        tokens = await register_and_login(client, email=email)
        headers_list.append({"Authorization": f"Bearer {tokens['access_token']}"})

    install_fake_generate(monkeypatch, exc=RoadNetUnavailable("all mirrors down"))
    r = await client.post("/assistant/creative", json={"shape": "heart", **ORIGIN},
                          headers=headers_list[0])
    assert r.status_code == 502
    assert r.json() == {"code": "ROADNET_UNAVAILABLE", "message": "路网服务暂时不可用，请稍后重试"}

    install_fake_generate(monkeypatch, exc=ValueError("不允许的外联地址"))
    r = await client.post("/assistant/creative", json={"shape": "heart", **ORIGIN},
                          headers=headers_list[1])
    assert r.status_code == 502
    assert r.json() == {"code": "ROADNET_UNAVAILABLE", "message": "路网服务配置不可用"}

    install_fake_generate(monkeypatch,
                          exc=ShapeFitError("NO_NETWORK_NEAR_START", "起点附近没有可用的路网"))
    r = await client.post("/assistant/creative", json={"shape": "heart", **ORIGIN},
                          headers=headers_list[2])
    assert r.status_code == 422
    assert r.json() == {"code": "NO_NETWORK_NEAR_START", "message": "起点附近没有可用的路网"}


async def test_get_creative_owner_and_404(api, db):
    _app, client = api
    tokens_a = await register_and_login(client, email="own@b.com")
    uid = await user_id_by_email(db, "own@b.com")
    row = CreativeRoute(user_id=uid, shape="heart", origin_lat=31.0, origin_lon=121.0,
                        radius_m=800.0, similarity=0.8, loop_km=4.0, access_km=0.2,
                        total_km=4.2, connector_km=0.0, has_climb=False, warnings=[],
                        result=canned_result("heart"))
    db.add(row)
    await db.commit()
    r = await client.get(f"/assistant/creative/{row.id}",
                         headers={"Authorization": f"Bearer {tokens_a['access_token']}"})
    assert r.status_code == 200
    payload = r.json()
    assert set(payload) == PAYLOAD_KEYS and payload["id"] == row.id

    # 他人的行 → 404（不泄露存在性）
    tokens_b = await register_and_login(client, email="other@b.com")
    r = await client.get(f"/assistant/creative/{row.id}",
                         headers={"Authorization": f"Bearer {tokens_b['access_token']}"})
    assert r.status_code == 404
    r = await client.get("/assistant/creative/999999",
                         headers={"Authorization": f"Bearer {tokens_a['access_token']}"})
    assert r.status_code == 404


async def test_creative_requires_auth(api):
    _app, client = api
    r = await client.post("/assistant/creative", json={"shape": "heart", **ORIGIN})
    assert r.status_code == 401
    r = await client.get("/assistant/creative/1")
    assert r.status_code == 401
