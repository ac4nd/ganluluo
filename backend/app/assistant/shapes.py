"""形状参数化库：关键词识别 + 归一化数学曲线采样。

纯函数、零依赖（仅 math 标准库）。所有形状输出 [-1,1] 单位空间的闭合点列
（首尾相同），供创意轨迹拼接引擎（creative.py）切边消费。
"""
import math

# 聊天文本关键词 → 形状名；按插入序遍历，首个命中的关键词胜出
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


def detect_shape(text: str) -> str | None:
    """文本包含任一形状关键词即返回对应形状名；未命中返回 None。"""
    for keyword, name in SHAPE_KEYWORDS.items():
        if keyword in text:
            return name
    return None


def _linspace_closed(n: int) -> list[float]:
    """[0, 2π] 均分 n 段、含两端点（n+1 个值）——保证参数曲线闭合（首尾相同）。"""
    return [2 * math.pi * i / n for i in range(n + 1)]


def _heart(n: int) -> list[tuple[float, float]]:
    """经典心形参数方程 x=16sin³t、y=13cost−5cos2t−2cos3t−cos4t。

    y 取负（规格约定）：数学坐标 y 向上、地图纬度向上，按 M9 计划对 y 做翻转
    适配地图绘制（爱心尖朝下）；除以幅值 17 归一化到约 [-1,1]。
    """
    pts = []
    for t in _linspace_closed(n):
        x = 16 * math.sin(t) ** 3 / 17
        y = -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)) / 17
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


def shape_edges(
    pts: list[tuple[float, float]],
) -> list[tuple[tuple[float, float], tuple[float, float], float]]:
    """相邻点切边：[(起点, 终点, 边长)]，i 取 0..len-2。

    闭合形状（末点==首点）最后一条边天然闭合回起点。
    """
    edges = []
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        edges.append((a, b, math.dist(a, b)))
    return edges
