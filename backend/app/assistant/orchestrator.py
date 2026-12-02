"""对话编排：澄清状态机 → 知识检索 → 工具调用循环 → SSE 事件流。

事件协议：{"type": "token"|"clarify"|"cards"|"sources"|"creative"|"creative_error"|
"quota_exceeded"|"done", "data": ...}。creative/creative_error 由 creative 流
（形状轨迹，无 LLM 调用）产出：creative.data 为 display_payload 地图载荷，
creative_error.data 为 {"code", "message"}。
"""
import json
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant import creative_service, knowledge
from app.assistant import session_store as session_service
from app.assistant import tools as tool_registry
from app.assistant.clarify import (
    CREATIVE_ORIGIN_ACTIONS,
    CREATIVE_ORIGIN_OPTIONS,
    apply_origin,
    creative_final_text,
    creative_reask_question,
    detect_intent,
    extract_slots,
    next_clarification,
    parse_origin,
)
from app.assistant.clarify_schemas import ClarifyState, LocationIn
from app.assistant.llm import Provider
from app.assistant.roadnet.overpass import RoadNetUnavailable
from app.assistant.shapefit.fit import ShapeFitError
from app.assistant.shapes import SHAPE_LABELS
from app.core.config import get_settings

# 跨域调用 admin 域 service（与 tools.py 调 sports 同模式）：用量写入唯一合法路径
from app.domains.admin.quota_service import QuotaStatus, record_usage
from app.domains.sports import profile_service
from app.models.assistant import AssistantSession
from app.models.user import User

PERSONA = "你是「甘露罗」户外助手，一位严谨、友善的户外路线顾问。"
MAX_TOOL_ROUNDS = 3
RECENT_LIMIT = 20


async def run_chat(session: AsyncSession, user: User, sess: AssistantSession,
                   message: str, provider: Provider,
                   quota: QuotaStatus | None = None,
                   location: LocationIn | None = None) -> AsyncIterator[dict]:
    """编排一轮对话：配额闸门 → 落库用户消息 → 澄清判定 → （creative 专属流）→ 检索 → 流式生成。"""
    # 配额闸门在用户消息落库之前：超额不落消息、不调 provider、不进检索。
    # allowed 为严格 <（恰好用满即拦截），由 get_status 判定后传入。
    if quota is not None and not quota.allowed:
        yield {"type": "quota_exceeded", "data": {
            "tier": user.quota_tier,
            "daily_chats_used": quota.daily_chats_used,
            "daily_chats_limit": quota.daily_chats_limit,
            "reset_at": "明天 00:00",
        }}
        yield {"type": "done"}
        return

    await session_service.append_message(session, sess, "user", message)

    state = ClarifyState(**sess.clarify) if sess.clarify else ClarifyState()
    intent = detect_intent(message)
    # 澄清链路进行中（上轮已追问且仍是 plan/creative）时，裸回答（如「徒步」、
    # 「好」）判为 chat 不应打断追问链：保留原意图继续收槽
    if state.round_no > 0 and state.intent in ("plan", "creative") and intent == "chat":
        intent = state.intent
    # 带位置的回复且形状已在澄清链中确定：位置是权威信息，消息文本不得改写意图或形状
    # （文本可能是前端自动填入的地名——「爱心湖」不能把五角星改成爱心，「XX攻略」不能把
    # 这一轮变成问答）
    location_replies_chain = (location is not None and state.round_no > 0
                              and state.intent == "creative" and "shape" in state.slots)
    if location_replies_chain:
        intent = "creative"
    chosen_shape = state.slots.get("shape")
    state = extract_slots(message, state).model_copy(update={"intent": intent})
    if location_replies_chain and chosen_shape is not None:
        state = state.model_copy(update={"slots": {**state.slots, "shape": chosen_shape}})

    # creative 意图走专属流（位置澄清 → 一/二级现成检索 → 三级路网拟合），
    # 全程无 LLM 调用、无知识检索
    if intent == "creative":
        async for event in _creative_flow(session, user, sess, message, state, location):
            yield event
        return

    clarification = next_clarification(state)
    if clarification is not None:
        state = state.model_copy(update={"round_no": state.round_no + 1,
                                         "asked": [*state.asked, str(clarification["slot"])]})
        await session_service.set_clarify(session, sess.id, state.model_dump())
        await session_service.append_message(session, sess, "assistant",
                                             str(clarification["question"]))
        yield {"type": "clarify", "data": clarification}
        yield {"type": "done"}
        return

    # 无需澄清：plan 意图且已收集槽位时保留状态（清掉 skip 瞬态键）供后续轮消费，
    # 其余情况清空
    if intent == "plan" and state.slots:
        state = state.model_copy(
            update={"slots": {k: v for k, v in state.slots.items() if k != "skip"}})
        await session_service.set_clarify(session, sess.id, state.model_dump())
    else:
        await session_service.set_clarify(session, sess.id, None)

    sources = await knowledge.search(session, message,
                                             sport=state.slots.get("sport") or None)
    if sources:
        yield {"type": "sources",
               "data": [{"source_name": s["source_name"], "chunk_no": s["chunk_no"]}
                        for s in sources]}

    profile = await profile_service.get_or_create(session, user.id)
    parts = [PERSONA,
             f"用户画像：运动偏好 {'/'.join(profile.sports) or '未知'}；体能等级 {profile.fitness}。"]
    if sess.summary:
        parts.append(f"会话摘要：{sess.summary}")
    known = {k: v for k, v in state.slots.items() if k != "skip"}
    if known:
        parts.append(f"用户已知偏好: {', '.join(f'{k}={v}' for k, v in known.items())}")
    system = "\n".join(parts)
    messages: list[dict] = [{"role": "system", "content": system}]
    if sources:
        messages.append({"role": "system",
                         "content": f"参考资料:\n{str(sources[0]['content'])[:400]}"})
    # 用户消息已 append，recent（含该条）即完整对话上下文
    recent = await session_service.recent_messages(session, sess.id, RECENT_LIMIT)
    messages.extend({"role": m.role, "content": m.content} for m in recent)

    text_parts: list[str] = []
    tool_round_used = False
    usage_written = False
    # model 取值提前到循环前（finally 断开补写复用）：provider 自带 model（OpenAICompat）
    # → 配置 llm_model → "unknown" 兜底。
    model = str(getattr(provider, "model", "") or get_settings().llm_model or "unknown")
    try:
        for _round in range(MAX_TOOL_ROUNDS):
            round_text: list[str] = []
            calls: list[dict] = []
            async for delta in provider.chat_stream(messages, tool_registry.TOOL_SPECS):
                if delta.type == "token" and delta.text:
                    round_text.append(delta.text)
                    # 同步进累计变量：断开（GeneratorExit）发生在 yield 点，此时本轮
                    # 尚未结束、round_text 还没合入累计，finally 须能看到已产出文本
                    text_parts.append(delta.text)
                    yield {"type": "token", "data": delta.text}
                elif delta.type == "tool_calls" and delta.tool_calls:
                    calls.extend(delta.tool_calls)
            if not calls:
                break
            tool_round_used = True
            # OpenAI wire 合规：先为每个 call 定 id（wire 原生 id 优先，无则按轮次
            # 合成 call_{round}_{index}），再组装 assistant/tool 两类消息——保证
            # tool 消息 tool_call_id 与 assistant.tool_calls[].id 一一对应（合成 id
            # 时两侧同源），否则真实 OpenAI 兼容 Provider 第二轮请求会 400。
            call_ids = [str(c.get("id") or f"call_{_round}_{i}") for i, c in enumerate(calls)]
            messages.append({"role": "assistant", "content": "".join(round_text),
                             "tool_calls": [{"id": cid, "type": "function",
                                             "function": {"name": str(c.get("name", "")),
                                                          "arguments": str(c.get("arguments", "{}"))}}
                                            for cid, c in zip(call_ids, calls)]})
            cards: list[dict] = []
            for call_id, call in zip(call_ids, calls):
                name = str(call.get("name", ""))
                try:
                    arguments = json.loads(call.get("arguments") or "{}")
                    if not isinstance(arguments, dict):
                        arguments = {}
                except json.JSONDecodeError:
                    arguments = {}
                try:
                    result = await tool_registry.execute_tool(session, user, name, arguments)
                except ValueError as exc:
                    result = {"error": str(exc)}
                content = json.dumps(result, ensure_ascii=False)[:2000]
                await session_service.append_message(session, sess, "tool", content,
                                                     tool_name=name)
                if name == "search_routes":
                    cards.extend(result.get("cards", []))
                messages.append({"role": "tool", "tool_call_id": call_id,
                                 "name": name, "content": content})
            if cards:
                yield {"type": "cards", "data": cards}

        await session_service.append_message(session, sess, "assistant", "".join(text_parts))
        # 用量写入（record_usage 是唯一合法路径）：流结束后按字符数 //2 估算一次写入。
        # prompt 取组装的 system 上下文+消息总字符数，completion 取生成正文；
        # 仅 LLM 生成轮记录（澄清追问轮未调用 provider，不写 llm_usage）。
        await record_usage(session, user.id, sess.id, model,
                           sum(len(str(m["content"])) for m in messages) // 2,
                           len("".join(text_parts)) // 2)
        usage_written = True
    finally:
        # I-1：客户端中途断开时 Starlette 取消生成器（aclose → GeneratorExit），生成主
        # 循环异常退出，正常尾部的 record_usage 不执行 → 真实 LLM 成本已发生却零计数，
        # 日配额可被"读 N 个 token 就断开"绕过。finally 里未写过且有产出（token 文本
        # 非空或工具轮发生）才补写：正常流恰好 1 条（usage_written 已置位跳过）、断开流
        # 补 1 条部分用量；clarify-only 等零产出路径不进 try，维持不写。
        if not usage_written and (text_parts or tool_round_used):
            await record_usage(session, user.id, sess.id, model,
                               sum(len(str(m["content"])) for m in messages) // 2,
                               len("".join(text_parts)) // 2)
    yield {"type": "done"}


# ---------- creative 流（形状轨迹，无 LLM 调用） ----------

async def _emit_creative_matches(session: AsyncSession, sess: AssistantSession,
                                 shape: str,
                                 matches: list[creative_service.ShapeRouteMatch],
                                 ) -> AsyncIterator[dict]:
    """一/二级命中收尾：cards 事件 + 助手文本（单 token 事件）+ done，清空澄清状态。"""
    text = f"为你找到 {len(matches)} 条现成的{SHAPE_LABELS.get(shape, shape)}路线。"
    await session_service.set_clarify(session, sess.id, None)
    await session_service.append_message(session, sess, "assistant", text)
    yield {"type": "cards", "data": creative_service.route_cards(matches)}
    yield {"type": "token", "data": text}
    yield {"type": "done"}


async def _creative_flow(session: AsyncSession, user: User, sess: AssistantSession,
                         message: str, state: ClarifyState,
                         location: LocationIn | None) -> AsyncIterator[dict]:
    """creative 意图专属流：origin 澄清 → 一级全库现成检索 → 二级就近检索 → 三级路网拟合。

    不调用 provider、不做知识检索；用量仅在三级生成成功后按 model="shapefit"
    记一条（与 LLM 轮同约定：字符数 //2 估算）。澄清/检索轮不记用量。
    """
    state = apply_origin(state, location, message)
    shape = state.slots.get("shape") or "heart"

    # origin 未定且追问预算未用完 → 先问位置（二问话术见下方一级为空分支）
    if "origin" not in state.slots:
        clarification = next_clarification(state)
        if clarification is not None:
            state = state.model_copy(update={"round_no": state.round_no + 1,
                                             "asked": [*state.asked, str(clarification["slot"])]})
            await session_service.set_clarify(session, sess.id, state.model_dump())
            await session_service.append_message(session, sess, "assistant",
                                                 str(clarification["question"]))
            yield {"type": "clarify", "data": clarification}
            yield {"type": "done"}
            return

    origin = parse_origin(state)
    if origin is not None:
        # 二级：该位置附近（50 km）的现成形状路线
        matches = await creative_service.find_shape_routes(session, shape, origin)
        if matches:
            async for event in _emit_creative_matches(session, sess, shape, matches):
                yield event
            return
        # 三级：现场拟合（引擎/数据源异常 → creative_error + 助手消息，不向上抛）
        try:
            row = await creative_service.generate(session, user, shape, origin)
        except ShapeFitError as exc:
            code, text = exc.code, str(exc)
        except RoadNetUnavailable:
            code, text = ("ROADNET_UNAVAILABLE",
                          "路网服务暂时不可用（公共路网数据源繁忙），请稍后重试")
        except ValueError:
            code, text = "ROADNET_UNAVAILABLE", "路网服务配置不可用"
        else:
            payload = creative_service.display_payload(row, row_id=row.id)
            summary = creative_service.summary_text(payload)
            await session_service.set_clarify(session, sess.id, None)
            await session_service.append_message(session, sess, "assistant", summary)
            # 生成成功即记用量（先于 creative 事件下发：断开发生在 yield 点时不漏计）
            await record_usage(session, user.id, sess.id, "shapefit",
                               len(message) // 2, len(summary) // 2)
            yield {"type": "creative", "data": payload}
            yield {"type": "done"}
            return
        await session_service.set_clarify(session, sess.id, None)
        await session_service.append_message(session, sess, "assistant", text)
        yield {"type": "creative_error", "data": {"code": code, "message": text}}
        yield {"type": "done"}
        return

    # 一级：不指定位置（或追问预算用尽仍未定）→ 全库现成形状路线
    matches = await creative_service.find_shape_routes(session, shape)
    if matches:
        async for event in _emit_creative_matches(session, sess, shape, matches):
            yield event
        return
    if state.slots.get("no_match_count") != "1":
        # 首次一级为空 → 换话术再问一次位置；移除再补回 origin 允许同槽位重问，
        # no_match_count 记"已空手而归一次"（二次为空 → 收尾文案，不成环）
        slots = dict(state.slots)
        slots["no_match_count"] = "1"
        state = state.model_copy(update={
            "slots": slots,
            "asked": [*[a for a in state.asked if a != "origin"], "origin"],
            "round_no": state.round_no + 1,
        })
        clarification = {
            "slot": "origin",
            "question": creative_reask_question(shape),
            "options": list(CREATIVE_ORIGIN_OPTIONS),
            "actions": [dict(a) for a in CREATIVE_ORIGIN_ACTIONS],
        }
        await session_service.set_clarify(session, sess.id, state.model_dump())
        await session_service.append_message(session, sess, "assistant",
                                             str(clarification["question"]))
        yield {"type": "clarify", "data": clarification}
        yield {"type": "done"}
        return
    # 二次为空且仍未指定位置 → 收尾（结束追问链，不再追问）
    await session_service.set_clarify(session, sess.id, None)
    text = creative_final_text(shape)
    await session_service.append_message(session, sess, "assistant", text)
    yield {"type": "token", "data": text}
    yield {"type": "done"}
