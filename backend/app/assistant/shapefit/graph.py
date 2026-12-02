"""路网图模型 + 本地米制坐标系 + 网格空间索引。纯函数、无 IO、确定性。

数据源（Overpass 路网、库内轨迹）与拟合引擎之间的唯一契约：
数据源只负责产出 NetworkGraph，引擎只消费 NetworkGraph 与 LocalFrame。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

EARTH_R_M = 6371008.8

# 步行代价系数（越小越优先）：步道/小路优先于机动车道路；未列出的 highway 取默认值
HIGHWAY_FACTOR: dict[str, float] = {
    "path": 1.0, "footway": 1.0, "pedestrian": 1.0, "steps": 1.0, "track": 1.0,
    "corridor": 1.0, "track_db": 1.0,
    "cycleway": 1.2,
    "living_street": 1.3, "residential": 1.4, "service": 1.4,
    "unclassified": 1.6, "road": 1.6,
    "tertiary": 1.8, "tertiary_link": 1.8,
    "secondary": 2.0, "secondary_link": 2.0,
    "primary": 2.4, "primary_link": 2.4,
}
DEFAULT_HIGHWAY_FACTOR = 1.6

# 需要攀爬的 OSM sac_scale 等级：T4 起需用双手辅助攀爬
CLIMB_SAC_SCALE = frozenset({"alpine_hiking", "demanding_alpine_hiking", "difficult_alpine_hiking"})
# 含攀爬边的代价放大：有替代路线时不选——宁可多绕（10 倍攀爬长度的路程）也不走攀爬段；
# 确实无路可绕时仍会用并如实标注，不隐藏
CLIMB_PENALTY = 10.0

# 本地等距圆柱近似可用的最大纬度：更高纬度每经度米数趋近 0，反算经度不稳定
MAX_ABS_LAT = 85.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """两坐标点间大圆距离（米）。"""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dlam = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlam / 2) ** 2
    return 2 * EARTH_R_M * math.asin(math.sqrt(a))


@dataclass(frozen=True, slots=True)
class NetNode:
    """路网节点；id 即 NetworkGraph.nodes 的键。"""

    lat: float
    lon: float


@dataclass(frozen=True, slots=True)
class NetEdge:
    """无向可通行边：相邻两个路网节点之间的一个路段。

    OSM 路网取 out geom 的相邻节点对，库内轨迹取相邻轨迹点对，因此边均为直线段。
    """

    u: int
    v: int
    length_m: float
    highway: str
    name: str | None = None
    source: str = "osm"  # "osm"（地图路网）| "track"（库内可行走轨迹）
    source_id: str | None = None  # OSM way id 或 routes.id
    sac_scale: str | None = None
    via_ferrata: bool = False

    @property
    def climb(self) -> bool:
        """是否含需要攀爬的路段：via ferrata 或 SAC T4 及以上。"""
        return self.via_ferrata or self.highway == "via_ferrata" or self.sac_scale in CLIMB_SAC_SCALE

    @property
    def cost_factor(self) -> float:
        """单位长度步行代价系数：道路等级系数 × 攀爬放大。"""
        return HIGHWAY_FACTOR.get(self.highway, DEFAULT_HIGHWAY_FACTOR) * (CLIMB_PENALTY if self.climb else 1.0)


@dataclass
class NetworkGraph:
    """无向路网图：节点表 + 边表 + 邻接表（节点 id → 边下标）。"""

    nodes: dict[int, NetNode]
    edges: list[NetEdge]
    adj: dict[int, list[int]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.adj = {}
        for idx, edge in enumerate(self.edges):
            if edge.u not in self.nodes or edge.v not in self.nodes:
                raise ValueError(f"边 {idx} 引用了不存在的节点")
            self.adj.setdefault(edge.u, []).append(idx)
            if edge.v != edge.u:
                self.adj.setdefault(edge.v, []).append(idx)


@dataclass(frozen=True, slots=True)
class Snap:
    """吸附结果：查询点落到某条边上的最近点。"""

    edge: int  # 边下标
    t: float  # 命中点在边上的位置：0=起点 u，1=终点 v（按本地长度比例）
    x: float
    y: float
    dist: float  # 命中点到查询点的米制距离


class LocalFrame:
    """以 (lat0, lon0) 为原点的本地米制坐标系（x 向东、y 向北，等距圆柱近似）。

    节点坐标一次性换算并按 cell_m 网格建空间索引，供吸附与寻路反复查询。
    长度一律取本地欧氏长度（与 haversine 偏差 < 0.1%），保证按 t 截取边时自洽。
    """

    def __init__(self, graph: NetworkGraph, lat0: float, lon0: float, cell_m: float = 200.0):
        if abs(lat0) > MAX_ABS_LAT:
            raise ValueError("纬度过高，本地米制坐标系不可用")
        if cell_m <= 0:
            raise ValueError("cell_m 必须为正")
        self.graph = graph
        self.lat0, self.lon0 = lat0, lon0
        self.cell = float(cell_m)
        self._kx = math.radians(1.0) * EARTH_R_M * math.cos(math.radians(lat0))  # 每经度米数
        self._ky = math.radians(1.0) * EARTH_R_M  # 每纬度米数
        self.node_xy: dict[int, tuple[float, float]] = {
            nid: self.to_xy(node.lat, node.lon) for nid, node in graph.nodes.items()}
        self.edge_len: list[float] = [math.dist(self.node_xy[e.u], self.node_xy[e.v]) for e in graph.edges]
        # 死路（一端为度 1 节点）的边：吸附到它意味着要走回头路，调用方可加惩罚避开
        self.stub: list[bool] = [len(graph.adj.get(e.u, ())) == 1 or len(graph.adj.get(e.v, ())) == 1
                                 for e in graph.edges]
        # 网格索引：边登记到其包围盒覆盖的所有格子（多登记只增加候选，不影响正确性）
        self._grid: dict[tuple[int, int], list[int]] = {}
        max_span = 200  # 跨越 200 格以上只可能是经度 ±180° 跳变：不索引，避免撑爆网格
        for idx, edge in enumerate(graph.edges):
            (x1, y1), (x2, y2) = self.node_xy[edge.u], self.node_xy[edge.v]
            if abs(x2 - x1) > max_span * self.cell or abs(y2 - y1) > max_span * self.cell:
                continue
            # 边的两端可沿任一方向：格子范围必须按 (min, max) 取，否则"从大格指向小格"的边
            # 会让 range 为空而完全不进索引（真实路网约半数的边是这种方向）
            cx1, cx2 = sorted((self._cell(x1), self._cell(x2)))
            cy1, cy2 = sorted((self._cell(y1), self._cell(y2)))
            for cx in range(cx1, cx2 + 1):
                for cy in range(cy1, cy2 + 1):
                    self._grid.setdefault((cx, cy), []).append(idx)

    def _cell(self, value: float) -> int:
        return math.floor(value / self.cell)

    def to_xy(self, lat: float, lon: float) -> tuple[float, float]:
        return ((lon - self.lon0) * self._kx, (lat - self.lat0) * self._ky)

    def to_latlon(self, x: float, y: float) -> tuple[float, float]:
        return (self.lat0 + y / self._ky, self.lon0 + x / self._kx)

    def point_on_edge(self, edge: int, t: float) -> tuple[float, float]:
        """边上参数 t 处的本地坐标。"""
        (x1, y1), (x2, y2) = self.node_xy[self.graph.edges[edge].u], self.node_xy[self.graph.edges[edge].v]
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))

    def snap(self, x: float, y: float, max_dist: float, stub_penalty: float = 0.0) -> Snap | None:
        """距 (x, y) 最近的边上一点（距离 ≤ max_dist），无则 None。

        stub_penalty > 0 时死路边按 dist + stub_penalty 参与比较与 max_dist 判定
        （返回的 Snap.dist 仍是真实几何距离），有通路可吸附时不把锚点吸到死路上。
        平局依次取边下标小者、t 小者，保证确定性。
        """
        if max_dist < 0 or stub_penalty < 0:
            return None
        best: Snap | None = None
        best_key: tuple[float, int, float] | None = None
        cx0, cy0 = self._cell(x), self._cell(y)
        reach = int(max_dist // self.cell) + 1  # 覆盖以查询点为中心、半径 max_dist 的全部格子
        for cx in range(cx0 - reach, cx0 + reach + 1):
            for cy in range(cy0 - reach, cy0 + reach + 1):
                for idx in self._grid.get((cx, cy), ()):
                    (x1, y1), (x2, y2) = self.node_xy[self.graph.edges[idx].u], self.node_xy[self.graph.edges[idx].v]
                    # 包围盒快速排除：最近点不可能比包围盒距离更近
                    if (x < min(x1, x2) - max_dist or x > max(x1, x2) + max_dist
                            or y < min(y1, y2) - max_dist or y > max(y1, y2) + max_dist):
                        continue
                    length = self.edge_len[idx]
                    if length == 0:
                        t, px, py = 0.0, x1, y1
                    else:
                        t = ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / (length * length)
                        t = min(1.0, max(0.0, t))
                        # 落在端点上的浮点残差归整为精确端点，便于下游按 t∈{0,1} 判定节点终点
                        if t < 1e-9:
                            t = 0.0
                        elif t > 1.0 - 1e-9:
                            t = 1.0
                        px, py = x1 + t * (x2 - x1), y1 + t * (y2 - y1)
                    dist = math.hypot(px - x, py - y)
                    if dist + (self.stub[idx] * stub_penalty) > max_dist:
                        continue
                    # 比较用有效距离：真实距离 + 死路惩罚
                    eff = dist + (self.stub[idx] * stub_penalty)
                    key = (eff, idx, t)
                    if best_key is None or key < best_key:
                        best_key, best = key, Snap(idx, t, px, py, dist)
        return best
