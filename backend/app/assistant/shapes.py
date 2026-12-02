"""形状参数化库：关键词/名称识别 + 归一化数学曲线采样 + 轮廓预处理纯函数。

纯函数、零依赖（仅 math/re 标准库）。所有形状输出 [-1,1] 单位空间的闭合点列
（首尾相同），供形状拟合引擎（shapefit/fit.py）经 normalize_closed 归一化后
放置到路网上消费。
"""
import math
import re
from collections.abc import Sequence

# 聊天文本关键词 → 形状名；按插入序遍历，首个命中的关键词胜出。
# 宽泛词（如“环形”“方形”）只用于意图识别；库内路线名匹配用严格模式 SHAPE_NAME_PATTERNS。
SHAPE_KEYWORDS: dict[str, str] = {
    "爱心": "heart",
    "心形": "heart",
    "heart": "heart",
    "圆形": "circle",
    "环形": "circle",
    "圆圈": "circle",
    "八字": "eight",
    "8字": "eight",
    "8 字": "eight",
    "五角星": "star",
    "星星": "star",
    "矩形": "rect",
    "方形": "rect",
}

# 形状名 → 中文标签（对话与卡片展示用）
SHAPE_LABELS: dict[str, str] = {
    "heart": "爱心",
    "circle": "圆形",
    "eight": "八字",
    "star": "五角星",
    "rect": "矩形",
}

# 库内路线“名称严格匹配”模式（按插入序遍历，首个命中胜出）。
# 严格：只认明确的形状命名，裸“环/圆/方”等宽泛子串不得命中——
# “环形栈道”不是圆形路线、“方形围屋”不是矩形路线。
SHAPE_NAME_PATTERNS: dict[str, str] = {
    "heart": r"爱心|心形|❤|heart",
    "circle": r"圆形|圆圈|正圆|circle",
    "eight": r"八字|8\s*字|eight",
    "star": r"五角星|星星|star",
    "rect": r"矩形|长方形|rect",
}


def detect_shape(text: str) -> str | None:
    """聊天文本包含任一形状关键词即返回对应形状名（意图识别用）；未命中返回 None。"""
    for keyword, name in SHAPE_KEYWORDS.items():
        if keyword in text:
            return name
    return None


def detect_shape_in_name(text: str) -> str | None:
    """路线名称严格匹配：命中任一形状的严格模式即返回形状名；未命中返回 None。"""
    for name, pattern in SHAPE_NAME_PATTERNS.items():
        if re.search(pattern, text):
            return name
    return None


def _linspace_closed(n: int) -> list[float]:
    """[0, 2π] 均分 n 段、含两端点（n+1 个值）——保证参数曲线闭合（首尾相同）。"""
    return [2 * math.pi * i / n for i in range(n + 1)]


def _heart(n: int) -> list[tuple[float, float]]:
    """经典心形参数方程 x=16sin³t、y=13cost−5cos2t−2cos3t−cos4t，除以幅值 17。

    注意：**不做 y 翻转**——参数方程本身尖朝 -y（t=π 处 y=-17 为尖端、
    t=0 处 y=5 为顶部凹口）。轮廓在地图上的最终朝向由拟合引擎的旋转搜索
    （shapefit/fit.py 的 rotations 候选）决定，形状库不预设翻转。
    """
    pts = []
    for t in _linspace_closed(n):
        x = 16 * math.sin(t) ** 3 / 17
        y = (13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)) / 17
        pts.append((x, y))
    pts[-1] = pts[0]  # 闭合端点精确回写（sin/cos 在 2π 处有 ~1e-16 浮点残差）
    return pts


def _circle(n: int) -> list[tuple[float, float]]:
    """正 N 边形逼近单位圆：角度均分、半径 1。"""
    pts = [(math.cos(t), math.sin(t)) for t in _linspace_closed(n)]
    pts[-1] = pts[0]  # 闭合端点精确回写（sin/cos 在 2π 处有 ~1e-16 浮点残差）
    return pts


def _eight(n: int) -> list[tuple[float, float]]:
    """8 字：利萨茹曲线 (sin t, sin 2t)，t ∈ [0, 2π] 自闭合。"""
    pts = [(math.sin(t), math.sin(2 * t)) for t in _linspace_closed(n)]
    pts[-1] = pts[0]  # 闭合端点精确回写（sin/cos 在 2π 处有 ~1e-16 浮点残差）
    return pts


def _star() -> list[tuple[float, float]]:
    """五角星：外半径 1 / 内半径 0.45，10 顶点内外交替（5 角）+ 闭合端点。"""
    pts = []
    for i in range(10):
        radius = 1.0 if i % 2 == 0 else 0.45
        angle = -math.pi / 2 + math.pi * i / 5  # 首顶点朝上
        pts.append((radius * math.cos(angle), radius * math.sin(angle)))
    pts.append(pts[0])
    return pts


def _rect() -> list[tuple[float, float]]:
    """矩形：四角 (±0.7, ±0.5) 逆时针顺序 + 闭合端点。"""
    corners = [(-0.7, -0.5), (0.7, -0.5), (0.7, 0.5), (-0.7, 0.5)]
    return corners + [corners[0]]


def build_shape(name: str, points_per_shape: int = 24) -> list[tuple[float, float]]:
    """按形状名采样归一化点列（[-1,1] 单位空间，闭合：首尾相同）。

    heart/circle/eight 采样 points_per_shape+1 点（含闭合端点）；
    star 固定 10 顶点+闭合（11 点）、rect 固定四角+闭合（5 点）。
    未知形状抛 ValueError("未知形状")。
    """
    if name == "heart":
        return _heart(points_per_shape)
    if name == "circle":
        return _circle(points_per_shape)
    if name == "eight":
        return _eight(points_per_shape)
    if name == "star":
        return _star()
    if name == "rect":
        return _rect()
    raise ValueError("未知形状")


# ---------- 轮廓预处理（拟合引擎前置步骤） ----------


def _strip_closing(points: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
    """去掉闭合重复点（末点与首点完全相同才视为闭合重复）；其余点原样保留。"""
    pts = [(float(p[0]), float(p[1])) for p in points]
    if len(pts) >= 2 and pts[-1] == pts[0]:
        return pts[:-1]
    return pts


def _perp_dist(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    """点 p 到直线 ab 的欧氏距离（a==b 时退化为点到点距离）。"""
    if a == b:
        return math.dist(p, a)
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    return abs((p[0] - ax) * dy - (p[1] - ay) * dx) / math.hypot(dx, dy)


def _dp(pts: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    """开放折线 Douglas-Peucker：保留两端点，首超差点严格大于取首个（确定性）。"""
    if len(pts) <= 2:
        return list(pts)
    dmax, idx = 0.0, 0
    for i in range(1, len(pts) - 1):
        d = _perp_dist(pts[i], pts[0], pts[-1])
        if d > dmax:
            dmax, idx = d, i
    if dmax > tol:
        left = _dp(pts[: idx + 1], tol)
        right = _dp(pts[idx:], tol)
        return left[:-1] + right
    return [pts[0], pts[-1]]


def simplify_closed(
    points: Sequence[Sequence[float]], tol: float
) -> list[tuple[float, float]]:
    """闭合折线 Douglas-Peucker 简化（拟合引擎的锚点提取）。

    输入可含/不含闭合重复点；输出不含闭合重复点、保留首点、按原折线顺序、
    至少 3 点（闭合多边形的最少顶点数，共线退化输入也有保底）。确定性：
    分割点取首超差点、闭合分割锚点取距首点最远点（平局取下标小者）。
    len(points) < 3、tol < 0、或去掉闭合重复点后不足 3 个不同顶点 → ValueError。
    """
    if len(points) < 3:
        raise ValueError("闭合折线至少需要 3 个点")
    if tol < 0:
        raise ValueError("容差 tol 不能为负")
    pts = _strip_closing(points)
    if len(pts) < 3:
        raise ValueError("闭合折线至少需要 3 个不同顶点")
    # 在首点处把环剪开成两条链：首点→最远点、最远点→首点（闭合），分别 DP 后拼接
    pivot, best = 1, -1.0
    for i in range(1, len(pts)):
        d = math.dist(pts[i], pts[0])
        if d > best:
            best, pivot = d, i
    first = _dp(pts[: pivot + 1], tol)
    second = _dp(pts[pivot:] + [pts[0]], tol)
    out = first[:-1] + second[:-1]
    if len(out) < 3:
        # 退化保底：整条闭合折线在 tol 内近似一条线段（如共线往返）。
        # 取距 (首点→pivot) 弦最远的内部点作为第三个顶点，按原折线顺序插入。
        interior = [i for i in range(1, len(pts)) if i != pivot]
        far_i, far_d = interior[0], -1.0
        for i in interior:
            d = _perp_dist(pts[i], pts[0], pts[pivot])
            if d > far_d:
                far_d, far_i = d, i
        q = pts[far_i]
        out = [pts[0], q, pts[pivot]] if far_i < pivot else [pts[0], pts[pivot], q]
    return out


def normalize_closed(
    points: Sequence[Sequence[float]],
) -> tuple[list[tuple[float, float]], tuple[float, float], float]:
    """闭合折线归一化：按弧长均匀重采样 256 点 → 平移缩放到质心在原点、最大半径 1。

    返回 (归一化点列, 质心, scale)。质心与 scale（最大半径）按输入坐标计；
    归一化点列不含闭合重复点。scale == 0（周长为 0 的退化输入）→ ValueError。
    拟合引擎与相似度都先经此归一化，因此对输入的尺度/平移不敏感。
    """
    pts = _strip_closing(points)
    if not pts:
        raise ValueError("闭合折线周长为 0（scale == 0）")
    # 闭合折线逐段弧长（含末点→首点的闭合段）
    n = len(pts)
    seglen = [math.dist(pts[i], pts[(i + 1) % n]) for i in range(n)]
    total = sum(seglen)
    if total == 0.0:
        raise ValueError("闭合折线周长为 0（scale == 0）")
    samples: list[tuple[float, float]] = []
    seg_i, seg_acc = 0, 0.0  # 当前段下标与该段起点处的累计弧长
    for k in range(256):
        target = total * k / 256
        while seg_acc + seglen[seg_i] < target:  # 目标位置推进到所在段
            seg_acc += seglen[seg_i]
            seg_i = (seg_i + 1) % n
        seg = seglen[seg_i]
        t = (target - seg_acc) / seg if seg > 0 else 0.0
        ax, ay = pts[seg_i]
        bx, by = pts[(seg_i + 1) % n]
        samples.append((ax + t * (bx - ax), ay + t * (by - ay)))
    cx = sum(x for x, _ in samples) / 256
    cy = sum(y for _, y in samples) / 256
    scale = max(math.hypot(x - cx, y - cy) for x, y in samples)
    if scale == 0.0:
        raise ValueError("闭合折线周长为 0（scale == 0）")
    return [((x - cx) / scale, (y - cy) / scale) for x, y in samples], (cx, cy), scale


def densify_closed(
    points: Sequence[Sequence[float]], max_spacing: float
) -> list[tuple[float, float]]:
    """闭合折线加密：任何超过 max_spacing 的弦段被均匀分割，使相邻点距都不超限。

    输入可含/不含闭合重复点；输出不含闭合重复点、保留首点、按原折线顺序、
    确定性（分割数 = ceil(弦长/max_spacing)，插值点均布）。max_spacing ≤ 0
    → ValueError。拟合引擎用它给 DP 简化后的锚点补中间锚点——简化弦对真实
    轮廓的偏差 ≤ DP 容差，故插值点仍贴着轮廓。
    """
    if max_spacing <= 0:
        raise ValueError("max_spacing 必须为正")
    pts = _strip_closing(points)
    n = len(pts)
    out: list[tuple[float, float]] = []
    for i in range(n):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % n]
        out.append((ax, ay))
        d = math.dist((ax, ay), (bx, by))
        if d > max_spacing:
            k = math.ceil(d / max_spacing)
            for j in range(1, k):
                t = j / k
                out.append((ax + t * (bx - ax), ay + t * (by - ay)))
    return out
