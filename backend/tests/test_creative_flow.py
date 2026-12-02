"""creative 对话流程：origin 澄清 → 一/二级现成检索 → 三级拟合 → 失败兜底。

FakeProvider 作探针断言 provider 全程未被调用（creative 流无 LLM）；generate 打桩
返回合成结果行（离线），错误分支按异常类型注入。
"""
import json
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.assistant import creative_service
from app.assistant.gcj02 import wgs84_to_gcj02
from app.assistant.llm import Delta, FakeProvider
from app.assistant.roadnet.overpass import RoadNetUnavailable
from app.assistant.router import assistant_provider
from app.assistant.session_store import recent_messages
from app.assistant.shapefit.fit import ShapeFitError
from app.core.db import get_session
from app.main import create_app
from app.models.assistant import AssistantSession
from app.models.creative import CreativeRoute
from app.models.quota import LlmUsage
from app.models.route import Route

from .test_auth_login import register_and_login
from .test_creative_api import install_fake_generate
from .test_creative_service import CENTER, PAYLOAD_KEYS


@pytest_asyncio.fixture
async def chat(db):
    """(app, client)：db 会话已覆盖，provider/generate 由各测试注入。"""
    app = create_app()

    async def override():
        yield db

    app.dependency_overrides[get_session] = override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield app, c


def parse_events(body: str) -> list[dict]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


async def post_chat(client, token: str, message: str, session_id: str | None = None,
                    location: dict | None = None):
    body: dict = {"session_id": session_id, "message": message}
    if location is not None:
        body["location"] = location
    return await client.post("/assistant/chat", json=body,
                             headers={"Authorization": f"Bearer {token}"})


def spy_provider(app) -> FakeProvider:
    """单轮空脚本 Provider，兼作调用探针（creative 流断言 calls == []）。"""
    provider = FakeProvider(turns=[[Delta(type="done")]])
    app.dependency_overrides[assistant_provider] = lambda: provider
    return provider


async def seed_named_route(db, name: str = "爱心古道") -> Route:
    route = Route(name=name, region="测试区", sport="hiking", distance_km=5.0)
    db.add(route)
    await db.commit()
    return route


async def first_clarify(chat, email: str) -> tuple[str, list[dict], str]:
    """首轮"爱心"请求 → (session_id, 事件列表, token)，断言首问为 origin 追问。"""
    app, client = chat
    spy_provider(app)
    tokens = await register_and_login(client, email=email)
    r = await post_chat(client, tokens["access_token"], "我需要一条爱心形状的轨迹")
    assert r.status_code == 200
    events = parse_events(r.text)
    assert events[0]["type"] == "session"
    clarify = [e for e in events if e["type"] == "clarify"]
    assert len(clarify) == 1 and clarify[0]["data"]["slot"] == "origin"
    return events[0]["data"], events, tokens["access_token"]


# ---------- 首问 ----------


async def test_first_turn_asks_origin_with_options_and_actions(chat, db):
    app, _client = chat
    provider = spy_provider(app)
    session_id, events, _token = await first_clarify(chat, "cf1@b.com")
    clarify = next(e for e in events if e["type"] == "clarify")["data"]
    assert clarify["options"] == ["不指定，找现成的"]
    assert clarify["actions"] == [{"type": "current_location", "label": "用我的当前位置"},
                                  {"type": "pick_location", "label": "在地图上选位置"}]
    assert "爱心" in clarify["question"]
    assert events[-1]["type"] == "done"
    assert provider.calls == []  # 澄清轮无 LLM
    row = await db.get(AssistantSession, session_id)
    assert row.clarify["intent"] == "creative"
    assert row.clarify["slots"]["shape"] == "heart"
    assert row.clarify["asked"] == ["origin"] and row.clarify["round_no"] == 1
    msgs = await recent_messages(db, session_id)
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[-1].content == clarify["question"]


async def test_bare_answer_keeps_creative_chain(chat, db):
    """澄清链中的裸回答不打断 creative 链：继续追问同一槽位，provider 仍未被调用。"""
    app, client = chat
    provider = spy_provider(app)
    session_id, _events, token = await first_clarify(chat, "cf2@b.com")
    r = await post_chat(client, token, "好", session_id=session_id)
    assert r.status_code == 200
    events = parse_events(r.text)
    clarify = [e for e in events if e["type"] == "clarify"]
    assert len(clarify) == 1 and clarify[0]["data"]["slot"] == "origin"
    assert not any(e["type"] == "token" for e in events)
    assert provider.calls == []
    row = await db.get(AssistantSession, session_id)
    assert row.clarify["intent"] == "creative" and row.clarify["round_no"] == 2
    assert row.clarify["asked"] == ["origin", "origin"]


async def test_shape_switch_updates_slot(chat, db):
    """链中进行中换形状关键词 → shape 槽更新，问题文案随形状变化。"""
    app, client = chat
    spy_provider(app)
    session_id, _events, token = await first_clarify(chat, "cf3@b.com")
    r = await post_chat(client, token, "改成五角星吧", session_id=session_id)
    events = parse_events(r.text)
    clarify = [e for e in events if e["type"] == "clarify"]
    assert len(clarify) == 1 and clarify[0]["data"]["slot"] == "origin"
    assert "五角星" in clarify[0]["data"]["question"]
    row = await db.get(AssistantSession, session_id)
    assert row.clarify["slots"]["shape"] == "star"


# ---------- ChatIn.location 直达三级 ----------


async def test_location_wgs84_skips_question_and_generates(chat, db, monkeypatch):
    app, client = chat
    provider = spy_provider(app)
    calls = install_fake_generate(monkeypatch)
    tokens = await register_and_login(client, email="cf4@b.com")
    token = tokens["access_token"]
    r = await post_chat(client, token, "我想要一条爱心轨迹",
                        location={"lat": CENTER[0], "lon": CENTER[1], "coords": "wgs84",
                                  "name": "人民公园"})
    assert r.status_code == 200
    events = parse_events(r.text)
    assert not any(e["type"] == "clarify" for e in events)
    creative = [e for e in events if e["type"] == "creative"]
    assert len(creative) == 1
    payload = creative[0]["data"]
    assert set(payload) == PAYLOAD_KEYS and payload["coords"] == "gcj02"
    assert payload["shape"] == "heart" and payload["shape_label"] == "爱心"
    assert events[-1]["type"] == "done"
    assert provider.calls == []  # 三级也无 LLM
    # origin 原样入参（wgs84）
    assert calls[0]["origin"] == pytest.approx([CENTER[0], CENTER[1]])
    # 落库行 + 摘要助手消息 + shapefit 用量 + 澄清状态清空
    rows = (await db.execute(select(CreativeRoute))).scalars().all()
    assert len(rows) == 1 and rows[0].shape == "heart"
    session_id = events[0]["data"]
    msgs = await recent_messages(db, session_id)
    assert msgs[-1].role == "assistant"
    assert msgs[-1].content == creative_service.summary_text(payload)
    assert "规划出一条爱心路线" in msgs[-1].content
    usage = (await db.execute(
        select(LlmUsage).where(LlmUsage.model == "shapefit"))).scalars().all()
    assert len(usage) == 1
    row = await db.get(AssistantSession, session_id)
    assert row.clarify is None


async def test_location_gcj02_converted_to_wgs84(chat, db, monkeypatch):
    app, client = chat
    spy_provider(app)
    install_fake_generate(monkeypatch)
    tokens = await register_and_login(client, email="cf5@b.com")
    glat, glon = wgs84_to_gcj02(*CENTER)
    r = await post_chat(client, tokens["access_token"], "我想要一条爱心轨迹",
                        location={"lat": glat, "lon": glon, "coords": "gcj02"})
    events = parse_events(r.text)
    assert not any(e["type"] == "clarify" for e in events)
    rows = (await db.execute(select(CreativeRoute))).scalars().all()
    # gcj02 入参已反偏移：落库 origin 与原始 WGS-84 值一致（往返误差 < 1e-6°）
    assert abs(rows[0].origin_lat - CENTER[0]) < 1e-6
    assert abs(rows[0].origin_lon - CENTER[1]) < 1e-6


# ---------- 一级：不指定位置 ----------


async def test_any_location_finds_existing_routes(chat, db):
    app, client = chat
    provider = spy_provider(app)
    route = await seed_named_route(db, "爱心古道")
    session_id, _events, token = await first_clarify(chat, "cf6@b.com")
    r = await post_chat(client, token, "不指定，找现成的", session_id=session_id)
    assert r.status_code == 200
    events = parse_events(r.text)
    cards = [e for e in events if e["type"] == "cards"]
    assert cards and cards[0]["data"][0]["id"] == route.id
    assert cards[0]["data"][0]["match"] is None  # 名称命中无几何相似度
    texts = [e["data"] for e in events if e["type"] == "token"]
    assert texts == ["为你找到 1 条现成的爱心路线。"]
    assert events[-1]["type"] == "done"
    assert provider.calls == []
    row = await db.get(AssistantSession, session_id)
    assert row.clarify is None


async def test_any_location_empty_then_reask_then_final(chat, db):
    """一级为空 → 换话术再问一次；再次不指定 → 收尾文案（不成环）。"""
    app, client = chat
    provider = spy_provider(app)
    session_id, _events, token = await first_clarify(chat, "cf7@b.com")
    r2 = await post_chat(client, token, "不指定", session_id=session_id)
    events2 = parse_events(r2.text)
    clarify2 = [e for e in events2 if e["type"] == "clarify"]
    assert len(clarify2) == 1
    assert clarify2[0]["data"]["question"].startswith("库里暂时没有现成的爱心路线")
    assert clarify2[0]["data"]["options"] == ["不指定，找现成的"]
    assert clarify2[0]["data"]["actions"]
    assert not any(e["type"] == "cards" for e in events2)
    row = await db.get(AssistantSession, session_id)
    assert row.clarify["slots"]["no_match_count"] == "1"
    assert row.clarify["asked"] == ["origin"] and row.clarify["round_no"] == 2

    r3 = await post_chat(client, token, "不指定", session_id=session_id)
    events3 = parse_events(r3.text)
    assert not any(e["type"] == "clarify" for e in events3)
    texts = [e["data"] for e in events3 if e["type"] == "token"]
    assert texts == ["库里暂时没有现成的爱心路线，也可以指定一个位置让我现场规划。"]
    assert events3[-1]["type"] == "done"
    row = await db.get(AssistantSession, session_id)
    assert row.clarify is None
    msgs = await recent_messages(db, session_id)
    assert msgs[-1].role == "assistant" and msgs[-1].content == texts[-1]
    assert provider.calls == []


async def test_vague_reply_after_reask_gets_final_text_not_fourth_question(chat, db):
    """审查 M-4：一级为空再问之后，模糊回复不再用首问话术追问，直接收尾（不成环）。"""
    app, client = chat
    provider = spy_provider(app)
    session_id, _events, token = await first_clarify(chat, "cf7b@b.com")
    await post_chat(client, token, "不指定", session_id=session_id)  # 一级为空 → 再问
    r = await post_chat(client, token, "嗯", session_id=session_id)
    events = parse_events(r.text)
    assert not any(e["type"] == "clarify" for e in events)
    texts = [e["data"] for e in events if e["type"] == "token"]
    assert texts == ["库里暂时没有现成的爱心路线，也可以指定一个位置让我现场规划。"]
    assert events[-1]["type"] == "done"
    row = await db.get(AssistantSession, session_id)
    assert row.clarify is None and provider.calls == []


async def test_location_reply_cannot_change_shape_or_intent(chat, db, monkeypatch):
    """审查 I-1 回归：带位置的回复里，消息文本（前端自动填入的地名）不得改写形状或意图。"""
    app, client = chat
    provider = spy_provider(app)
    calls = install_fake_generate(monkeypatch)
    tokens = await register_and_login(client, email="cf7c@b.com")
    token = tokens["access_token"]
    loc = {"lat": CENTER[0], "lon": CENTER[1], "coords": "wgs84"}
    # 场景 A：要的是五角星，选的地名叫"爱心湖"（命中形状关键词）→ 仍生成五角星
    r = await post_chat(client, token, "我想走一条五角星轨迹")
    session_id = parse_events(r.text)[0]["data"]
    r = await post_chat(client, token, "在「爱心湖」附近", session_id=session_id,
                        location={**loc, "name": "爱心湖"})
    events = parse_events(r.text)
    assert [e["type"] for e in events if e["type"] == "creative"] == ["creative"]
    assert events[-1]["type"] == "done"
    assert calls[-1]["shape"] == "star"
    assert provider.calls == []
    # 场景 B：地名含"攻略"（命中 info 关键词）→ 仍是 creative 流，不调 LLM、不丢位置
    tokens = await register_and_login(client, email="cf7d@b.com")
    token = tokens["access_token"]
    r = await post_chat(client, token, "我想走一条八字轨迹")
    session_id = parse_events(r.text)[0]["data"]
    r = await post_chat(client, token, "在「环湖攻略」附近", session_id=session_id,
                        location={**loc, "name": "环湖攻略"})
    events = parse_events(r.text)
    assert [e["type"] for e in events if e["type"] == "creative"] == ["creative"]
    assert calls[-1]["shape"] == "eight"
    assert calls[-1]["origin"] == pytest.approx([CENTER[0], CENTER[1]])
    assert provider.calls == []


async def test_location_latitude_beyond_85_is_rejected(chat, db):
    """审查 M-3：极地纬度在入口 422，而不是流到引擎被误报成"服务配置不可用"。"""
    _app, client = chat
    spy_provider(_app)
    tokens = await register_and_login(client, email="cf7e@b.com")
    r = await post_chat(client, tokens["access_token"], "我想走一条爱心轨迹",
                        location={"lat": 89.0, "lon": 0.0, "coords": "wgs84"})
    assert r.status_code == 422


async def test_location_empty_tier2_falls_through_to_generate(chat, db, monkeypatch):
    """二级（origin 附近）无现成 → 直接三级拟合。"""
    app, client = chat
    provider = spy_provider(app)
    install_fake_generate(monkeypatch)
    await seed_named_route(db, "爱心古道")  # 在库里但远离 origin → 二级不命中
    tokens = await register_and_login(client, email="cf8@b.com")
    token = tokens["access_token"]
    r = await post_chat(client, token, "我想要一条爱心轨迹",
                        location={"lat": CENTER[0], "lon": CENTER[1], "coords": "wgs84"})
    events = parse_events(r.text)
    assert not any(e["type"] == "clarify" for e in events)
    assert not any(e["type"] == "cards" for e in events)
    assert any(e["type"] == "creative" for e in events)
    assert provider.calls == []


# ---------- 三级失败兜底 ----------


async def test_generate_failures_creative_error(chat, db, monkeypatch):
    app, client = chat
    provider = spy_provider(app)
    cases = [
        (RoadNetUnavailable("mirrors busy"), "ROADNET_UNAVAILABLE",
         "路网服务暂时不可用（公共路网数据源繁忙），请稍后重试"),
        (ValueError("不允许的外联地址"), "ROADNET_UNAVAILABLE", "路网服务配置不可用"),
        (ShapeFitError("LOW_QUALITY", "附近路网太稀疏"), "LOW_QUALITY", "附近路网太稀疏"),
    ]
    for i, (exc, code, message) in enumerate(cases):
        tokens = await register_and_login(client, email=f"cfe{i}@b.com")
        install_fake_generate(monkeypatch, exc=exc)
        r = await post_chat(client, tokens["access_token"], "我想要一条爱心轨迹",
                            location={"lat": CENTER[0], "lon": CENTER[1], "coords": "wgs84"})
        assert r.status_code == 200
        events = parse_events(r.text)
        errors = [e for e in events if e["type"] == "creative_error"]
        assert len(errors) == 1 and errors[0]["data"] == {"code": code, "message": message}
        assert not any(e["type"] == "creative" for e in events)
        assert events[-1]["type"] == "done"
        # 失败文案落库为助手消息，澄清状态清空，无 shapefit 用量
        msgs = await recent_messages(db, events[0]["data"])
        assert msgs[-1].role == "assistant" and msgs[-1].content == message
        row = await db.get(AssistantSession, events[0]["data"])
        assert row.clarify is None
        usage = (await db.execute(
            select(LlmUsage).where(LlmUsage.model == "shapefit"))).scalars().all()
        assert usage == []
    assert provider.calls == []


# ---------- openapi.json 契约 ----------


def test_openapi_contains_creative_endpoints_and_schemas():
    path = Path(__file__).resolve().parents[1] / "openapi.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    assert "/assistant/creative" in schema["paths"]
    assert "/assistant/creative/{creative_id}" in schema["paths"]
    schemas = schema["components"]["schemas"]
    assert "CreativeIn" in schemas and "LocationIn" in schemas
    assert "location" in schemas["ChatIn"]["properties"]
