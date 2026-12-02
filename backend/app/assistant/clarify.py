"""澄清状态机：意图判定、槽位抽取、追问决策。"""

import re
from datetime import date, timedelta

from app.assistant.clarify_schemas import ClarifyState, LocationIn
from app.assistant.gcj02 import gcj02_to_wgs84
from app.assistant.shapes import SHAPE_LABELS, detect_shape

PLAN_KEYWORDS = ("推荐", "规划", "想去", "走一条", "安排")
INFO_KEYWORDS = ("怎么", "是什么", "攻略", "介绍")

SPORT_KEYWORDS: dict[str, str] = {
    "徒步": "hiking",
    "爬山": "hiking",
    "越野跑": "trail-running",
    "骑行": "cycling",
    "露营": "camping",
    "滑雪": "skiing",
    "溯溪": "stream",
    "攀岩": "climbing",
    "定向": "orienteering",
}

# 种子路线地区词表（ROUTES 地区匹配用）
REGION_KEYWORDS = (
    "雨崩", "虎跳峡", "五台山", "太行", "武功山", "徽杭", "梅里", "迪庆", "香格里拉",
    "山西", "河南", "江西", "安徽", "浙江", "云南",
)

DATE_RE = re.compile(r"周六|周日|周末|周[一二三四五]?|明天|后天|\d{1,2}月\d{1,2}[日号]")
LENGTH_RE = re.compile(r"(\d{1,3})\s*(?:km|公里|千米)")
SKIP_KEYWORDS = ("随便", "都行", "无所谓", "推荐", "推荐就好", "你定")

# creative 意图下用户明确“不给位置”的短语（apply_origin 判 origin="any"）
NO_LOCATION_KEYWORDS = ("不指定", "不限", "随便", "哪里都行", "都可以", "都行", "你定",
                        "无所谓", "找现成", "直接推荐")

# 追问顺序：sport > region > date
SLOT_PRIORITY = ("sport", "region", "date")
MAX_ROUNDS = 3

CLARIFY_QUESTIONS: dict[str, tuple[str, list[str]]] = {
    "sport": ("想做哪类运动？", ["徒步", "越野跑", "骑行", "露营", "滑雪"]),
    "region": ("想去哪个地区？", ["云南 迪庆", "山西 五台山", "河南 南太行", "江西 武功山"]),
    "date": ("大概哪天出发？", ["本周六", "本周日"]),
}

# creative 流的 origin 追问载荷：options 是纯文本 chip，actions 是客户端动作 chip
# （用我的当前位置 → 定位 SDK；在地图上选位置 → 地图选点），由前端执行后随
# ChatIn.location 回传。
CREATIVE_ORIGIN_OPTIONS: list[str] = ["不指定，找现成的"]
CREATIVE_ORIGIN_ACTIONS: list[dict[str, str]] = [
    {"type": "current_location", "label": "用我的当前位置"},
    {"type": "pick_location", "label": "在地图上选位置"},
]


def creative_origin_question(shape: str) -> str:
    """creative 首问：是否指定起点/位置（用形状中文名组句）。"""
    label = SHAPE_LABELS.get(shape, shape)
    return (f"要在指定位置走出{label}吗？指定起点或位置范围，我就在附近的路网上"
            f"为你规划；不指定的话，我先找现成的{label}路线。")


def creative_reask_question(shape: str) -> str:
    """creative 二问：库里一级检索无现成形状路线后的再追问。"""
    label = SHAPE_LABELS.get(shape, shape)
    return f"库里暂时没有现成的{label}路线。要不要指定一个位置？我在附近的路网上为你规划一条。"


def creative_final_text(shape: str) -> str:
    """creative 收尾文案：两次都不指定位置且库里无现成路线时结束追问链。"""
    label = SHAPE_LABELS.get(shape, shape)
    return f"库里暂时没有现成的{label}路线，也可以指定一个位置让我现场规划。"


def detect_intent(text: str) -> str:
    """关键词意图判定：creative（形状关键词且非问答）> plan（推荐/规划类）> info > chat。"""
    if detect_shape(text) is not None and not any(k in text for k in INFO_KEYWORDS):
        return "creative"
    if any(k in text for k in PLAN_KEYWORDS):
        return "plan"
    if any(k in text for k in INFO_KEYWORDS):
        return "info"
    return "chat"


_WEEKDAY_NUM: dict[str, int] = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6}


def _date_token(text: str) -> str | None:
    """文本中的第一个日期词（明天/后天/周X/周末/M月D日）；无 → None。

    extract_slots 存槽位原文，parse_date_text 负责转具体日期，共用同一抽取。
    """
    return m.group(0) if (m := DATE_RE.search(text)) else None


def _next_weekday(today: date, target: int) -> date:
    """今天（含）起下一个 target 星期（0=周一）。"""
    return today + timedelta(days=(target - today.weekday()) % 7)


def parse_date_text(text: str) -> date | None:
    """把文本中的日期词解析为具体日期；无日期词或无法确定 → None。

    明天/后天 → 今天偏移；周X/周末 → 今天（含）起下一个对应日；
    M月D日 → 今年，已过则顺延一年；裸"周"、非法月日 → None。
    """
    token = _date_token(text)
    if token is None:
        return None
    today = date.today()
    if token == "明天":
        return today + timedelta(days=1)
    if token == "后天":
        return today + timedelta(days=2)
    if token == "周末":
        return _next_weekday(today, 5)  # 周末按周六
    if token.startswith("周") and token[-1] in _WEEKDAY_NUM:
        return _next_weekday(today, _WEEKDAY_NUM[token[-1]])
    if (m := re.fullmatch(r"(\d{1,2})月(\d{1,2})[日号]", token)) is not None:
        try:
            parsed = date(today.year, int(m.group(1)), int(m.group(2)))
        except ValueError:  # 如 2月30日
            return None
        if parsed < today:  # 今年已过 → 明年同月日
            try:
                parsed = date(today.year + 1, int(m.group(1)), int(m.group(2)))
            except ValueError:  # 如今年 2月29日、明年非闰年
                return None
        return parsed
    return None  # 裸"周"无法确定星期


def extract_slots(text: str, state: ClarifyState) -> ClarifyState:
    """从用户消息抽取槽位，返回新状态（不改动入参；round_no 由调用方推进）。"""
    slots = dict(state.slots)
    for keyword, sport in SPORT_KEYWORDS.items():
        if keyword in text:
            slots["sport"] = sport
            break
    for region in REGION_KEYWORDS:
        if region in text:
            slots["region"] = region
            break
    if (date_token := _date_token(text)) is not None:
        slots["date"] = date_token
    if m := LENGTH_RE.search(text):
        slots["length"] = m.group(1)
    if (shape := detect_shape(text)) is not None:
        slots["shape"] = shape
    if any(k in text for k in SKIP_KEYWORDS):
        slots["skip"] = "1"
    return state.model_copy(update={"slots": slots})


def apply_origin(state: ClarifyState, location: LocationIn | None, text: str) -> ClarifyState:
    """creative 流：把本轮消息携带的位置（或“不给位置”短语）写入 origin 槽位。

    location 给定 → origin 存 "lat,lon"（WGS-84，gcj02 入参先反偏移，6 位小数），
    origin_name 存地名（无则空串）；否则文本命中“不指定”类短语 → origin="any"。
    都不满足时状态原样返回（origin 仍未定，交给 next_clarification 追问）。
    """
    slots = dict(state.slots)
    if location is not None:
        lat, lon = location.lat, location.lon
        if location.coords == "gcj02":
            lat, lon = gcj02_to_wgs84(lat, lon)
        slots["origin"] = f"{lat:.6f},{lon:.6f}"
        slots["origin_name"] = location.name or ""
        return state.model_copy(update={"slots": slots})
    if any(k in text for k in NO_LOCATION_KEYWORDS):
        slots["origin"] = "any"
        return state.model_copy(update={"slots": slots})
    return state


def parse_origin(state: ClarifyState) -> tuple[float, float] | None:
    """origin 槽位 → (lat, lon)；"any" 或缺失/格式非法 → None。"""
    raw = state.slots.get("origin")
    if not raw or raw == "any":
        return None
    parts = raw.split(",")
    if len(parts) != 2:
        return None
    try:
        return (float(parts[0]), float(parts[1]))
    except ValueError:
        return None


def origin_is_any(state: ClarifyState) -> bool:
    """用户是否明确“不指定位置”（origin="any"，走一级现成检索）。"""
    return state.slots.get("origin") == "any"


def next_clarification(state: ClarifyState) -> dict[str, object] | None:
    """澄清链下一步追问。

    creative：origin 槽未定且追问不足 2 次 → 返回位置追问（含 options/actions，
    二问——一级检索为空后的再追问——由 orchestrator 以不同话术自行构造）；一级检索
    已空手而归（no_match_count 已记）后不再用首问话术追问，避免同一问题反复出现。
    plan：缺槽且未超轮数上限且未 skip 时按优先级返回下一个追问。
    """
    if state.slots.get("skip"):
        return None
    if state.intent == "creative":
        if ("origin" not in state.slots and state.asked.count("origin") < 2
                and "no_match_count" not in state.slots):
            shape = state.slots.get("shape") or "heart"
            return {"slot": "origin", "question": creative_origin_question(shape),
                    "options": list(CREATIVE_ORIGIN_OPTIONS),
                    "actions": [dict(a) for a in CREATIVE_ORIGIN_ACTIONS]}
        return None
    if state.intent != "plan":
        return None
    missing = [s for s in SLOT_PRIORITY if s not in state.slots and s not in state.asked]
    if not missing or state.round_no >= MAX_ROUNDS:
        return None
    slot = missing[0]
    question, options = CLARIFY_QUESTIONS[slot]
    return {"slot": slot, "question": question, "options": options}
