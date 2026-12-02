"""路网寻路测试：Dijkstra 代价模型、同边捷径、t 截取、边界约束、确定性平局。"""
import math

import pytest

from app.assistant.shapefit.graph import (
    EARTH_R_M,
    LocalFrame,
    NetEdge,
    NetNode,
    NetworkGraph,
    Snap,
)
from app.assistant.shapefit.router import Path, route

LAT0, LON0 = 22.5, 114.0
M_PER_DEG = math.radians(1.0) * EARTH_R_M


def ll(x: float, y: float) -> NetNode:
    """本地米制坐标 → 节点（与 LocalFrame 同一套等距圆柱公式）。"""
    return NetNode(LAT0 + y / M_PER_DEG, LON0 + x / (M_PER_DEG * math.cos(math.radians(LAT0))))


def grid(nodes: dict[int, tuple[float, float]], pairs: list[tuple[int, int]], **edge_kw) -> NetworkGraph:
    coords = {nid: ll(*xy) for nid, xy in nodes.items()}
    edges = [NetEdge(u, v, math.dist(nodes[u], nodes[v]), edge_kw.pop("highway", "path"), **edge_kw)
             for u, v in pairs]
    edge_kw.clear()
    return NetworkGraph(coords, edges)


def frame_of(g: NetworkGraph) -> LocalFrame:
    return LocalFrame(g, LAT0, LON0)


def snap_at(frame: LocalFrame, edge: int, t: float) -> Snap:
    """在指定边的参数 t 处构造吸附点（模拟 snap 命中边内部/端点）。"""
    x, y = frame.point_on_edge(edge, t)
    return Snap(edge=edge, t=t, x=x, y=y, dist=0.0)


def assert_points(points: tuple, expected: tuple) -> None:
    """逐点近似比较（节点坐标经经纬度往返有 ~1e-10 浮点噪声）。"""
    assert len(points) == len(expected)
    for got, want in zip(points, expected):
        assert got == pytest.approx(want)


# ---------- 基本性质 ----------


def test_route_same_point_returns_zero_length_path():
    g = grid({0: (0, 0), 1: (200, 0)}, [(0, 1)])
    frame = frame_of(g)
    a = snap_at(frame, 0, 0.4)
    p = route(frame, a, a, max_cost=1000.0)
    assert p == Path(((a.x, a.y),), 0.0, ())


def test_route_along_same_edge_between_partial_points():
    g = grid({0: (0, 0), 1: (200, 0)}, [(0, 1)])
    frame = frame_of(g)
    p = route(frame, snap_at(frame, 0, 0.25), snap_at(frame, 0, 0.75), max_cost=1e9)
    assert p is not None
    assert_points(p.points, ((50.0, 0.0), (150.0, 0.0)))
    assert p.length_m == pytest.approx(100.0)
    assert p.edges == (0,)


def test_route_length_is_geometric_not_cost():
    g = grid({0: (0, 0), 1: (100, 0)}, [(0, 1)], highway="residential")  # 代价系数 1.4
    frame = frame_of(g)
    p = route(frame, snap_at(frame, 0, 0.0), snap_at(frame, 0, 1.0), max_cost=1e9)
    assert p is not None and p.length_m == pytest.approx(100.0)  # 几何长度，非 140 的代价


# ---------- 同边：沿边直达 vs 绕网络 ----------


def test_route_same_edge_prefers_cheaper_network_detour():
    # 方形：底边带 10 倍惩罚时绕三边更便宜
    g = grid({0: (0, 0), 1: (200, 0), 2: (200, 200), 3: (0, 200)}, [(0, 1), (1, 2), (2, 3), (3, 0)])
    frame = frame_of(g)
    p = route(frame, snap_at(frame, 0, 0.0), snap_at(frame, 0, 1.0), max_cost=1e9, penalty={0: 10.0})
    assert p is not None
    assert p.edges == (3, 2, 1)  # 0→3→2→1
    assert p.length_m == pytest.approx(600.0)
    assert_points(p.points, ((0.0, 0.0), (0.0, 200.0), (200.0, 200.0), (200.0, 0.0)))


def test_route_same_edge_without_penalty_keeps_direct():
    g = grid({0: (0, 0), 1: (200, 0), 2: (200, 200), 3: (0, 200)}, [(0, 1), (1, 2), (2, 3), (3, 0)])
    frame = frame_of(g)
    p = route(frame, snap_at(frame, 0, 0.0), snap_at(frame, 0, 1.0), max_cost=1e9)
    assert p is not None and p.edges == (0,) and p.length_m == pytest.approx(200.0)


def test_route_same_edge_along_beats_costlier_detour():
    # 绕行两段共 353.55（代价 1.0）> 沿底边 250：取沿边
    g = grid({0: (0, 0), 1: (250, 0), 2: (125, -125)}, [(0, 1), (0, 2), (2, 1)])
    frame = frame_of(g)
    p = route(frame, snap_at(frame, 0, 0.0), snap_at(frame, 0, 1.0), max_cost=1e9)
    assert p is not None
    assert p.edges == (0,)
    assert p.length_m == pytest.approx(250.0)


# ---------- 部分边截取与端点归并 ----------


def test_route_partial_edges_cut_at_t():
    g = grid({0: (0, 0), 1: (200, 0), 2: (200, 100)}, [(0, 1), (1, 2)])
    frame = frame_of(g)
    p = route(frame, snap_at(frame, 0, 0.25), snap_at(frame, 1, 0.5), max_cost=1e9)
    assert p is not None
    assert_points(p.points, ((50.0, 0.0), (200.0, 0.0), (200.0, 50.0)))
    assert p.length_m == pytest.approx(200.0)
    assert p.edges == (0, 1)


def test_route_node_snapped_endpoints_have_no_duplicate_vertices():
    g = grid({0: (0, 0), 1: (200, 0), 2: (200, 100)}, [(0, 1), (1, 2)])
    frame = frame_of(g)
    p = route(frame, snap_at(frame, 0, 0.0), snap_at(frame, 1, 0.5), max_cost=1e9)
    assert p is not None
    assert_points(p.points, ((0.0, 0.0), (200.0, 0.0), (200.0, 50.0)))
    assert p.edges == (0, 1)


def test_route_backward_partial_first_edge_recorded():
    # a 在边中段、b 在另一条边上：向 u 端反向走 a 边再转 e1 更近
    g = grid(
        {0: (0, 0), 1: (200, 0), 2: (0, 200), 3: (200, 200)},
        [(0, 1), (0, 2), (1, 3), (2, 3)],
    )
    frame = frame_of(g)
    p = route(frame, snap_at(frame, 0, 0.5), snap_at(frame, 1, 1.0), max_cost=1e9)
    assert p is not None
    assert p.edges == (0, 1)  # A→u（a 边反向部分）→(e1)→B
    assert_points(p.points, ((100.0, 0.0), (0.0, 0.0), (0.0, 200.0)))
    assert p.length_m == pytest.approx(300.0)


# ---------- max_cost 与可达性 ----------


def test_route_max_cost_prunes():
    g = grid({0: (0, 0), 1: (200, 0)}, [(0, 1)])
    frame = frame_of(g)
    assert route(frame, snap_at(frame, 0, 0.0), snap_at(frame, 0, 1.0), max_cost=199.9) is None


def test_route_unreachable_returns_none():
    g = grid({0: (0, 0), 1: (200, 0), 2: (5000, 5000), 3: (5200, 5000)},
             [(0, 1), (2, 3)])
    frame = frame_of(g)
    p = route(frame, snap_at(frame, 0, 0.0), snap_at(frame, 1, 0.0), max_cost=1e9)
    assert p is None  # b 在另一连通分量上


def test_route_same_edge_along_still_works_when_network_unreachable():
    g = grid({0: (0, 0), 1: (200, 0), 2: (5000, 5000), 3: (5200, 5000)},
             [(0, 1), (2, 3)])
    frame = frame_of(g)
    p = route(frame, snap_at(frame, 0, 0.5), snap_at(frame, 0, 0.75), max_cost=1e9)
    assert p is not None and p.edges == (0,)
    assert p.length_m == pytest.approx(50.0)


# ---------- bounds 边界约束 ----------


def test_route_bounds_restricts_expansion_endpoints_exempt():
    # 直径中点 1(150,0) 落在界外且非吸附边端点；吸附边端点 0/2/3 豁免 → 被迫绕 3
    g = grid(
        {0: (0, 0), 1: (150, 0), 2: (300, 0), 3: (150, -150)},
        [(0, 1), (1, 2), (0, 3), (3, 2)],
    )
    frame = frame_of(g)
    a = snap_at(frame, 2, 0.0)  # A=节点0（吸附边端点 {0,3}）
    b = snap_at(frame, 3, 1.0)  # B=节点2（吸附边端点 {3,2}；节点1 无豁免）
    free = route(frame, a, b, max_cost=1e9)
    assert free is not None and free.edges == (0, 1)  # 无界：走直径
    boxed = route(frame, a, b, max_cost=1e9, bounds=(-10.0, -160.0, 310.0, -10.0))
    assert boxed is not None
    assert boxed.edges == (2, 3)  # 绕界外中点：0→3→2
    assert boxed.length_m == pytest.approx(2 * math.hypot(150.0, 150.0))


def test_route_bounds_without_feasible_path_returns_none():
    # 链 A—M1—X—M2—B：界外 X 是唯一中间通道（M1/M2 是吸附边端点，豁免）→ 无可行路径
    g = grid(
        {0: (0, 0), 1: (100, 0), 2: (200, 0), 3: (300, 0), 4: (400, 0)},
        [(0, 1), (1, 2), (2, 3), (3, 4)],
    )
    frame = frame_of(g)
    a = snap_at(frame, 0, 0.0)  # 端点 {0, 1}
    b = snap_at(frame, 3, 1.0)  # 端点 {3, 4}；节点 2 无豁免
    assert route(frame, a, b, max_cost=1e9) is not None  # 无界可达
    assert route(frame, a, b, max_cost=1e9, bounds=(-10.0, -10.0, 410.0, -10.0)) is None


# ---------- 确定性 ----------


def test_route_deterministic_tie_breaks_by_node_id():
    # 菱形两支等长：应取经较小节点 id（C=2）的一支，且两次调用结果逐字段相等
    g = grid(
        {0: (0, 0), 1: (200, 0), 2: (100, -100), 3: (100, 100)},
        [(0, 2), (2, 1), (0, 3), (3, 1)],
    )
    frame = frame_of(g)
    a, b = snap_at(frame, 0, 0.0), snap_at(frame, 1, 1.0)
    p1 = route(frame, a, b, max_cost=1e9)
    p2 = route(frame, a, b, max_cost=1e9)
    assert p1 == p2
    assert p1 is not None and p1.edges == (0, 1)
    assert p1.length_m == pytest.approx(2 * math.hypot(100.0, 100.0))


def test_route_deterministic_with_penalties():
    g = grid({0: (0, 0), 1: (200, 0), 2: (200, 200), 3: (0, 200)}, [(0, 1), (1, 2), (2, 3), (3, 0)])
    frame = frame_of(g)
    a, b = snap_at(frame, 0, 0.25), snap_at(frame, 0, 0.75)
    p1 = route(frame, a, b, max_cost=1e9, penalty={0: 5.0})
    p2 = route(frame, a, b, max_cost=1e9, penalty={0: 5.0})
    assert p1 == p2
