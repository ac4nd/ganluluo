"""路网图模型 + 本地米制坐标系 + 空间索引：几何性质单测（纯函数，无 IO）。"""
import math

import pytest

from app.assistant.shapefit.graph import (
    EARTH_R_M,
    LocalFrame,
    NetEdge,
    NetNode,
    NetworkGraph,
    haversine_m,
)

LAT0, LON0 = 22.5, 114.0
M_PER_DEG = math.radians(1.0) * EARTH_R_M  # 每纬度米数


def ll(x: float, y: float) -> NetNode:
    """本地米制坐标 → 节点（与 LocalFrame 同一套等距圆柱公式）。"""
    return NetNode(LAT0 + y / M_PER_DEG, LON0 + x / (M_PER_DEG * math.cos(math.radians(LAT0))))


def grid(nodes: dict[int, tuple[float, float]], pairs: list[tuple[int, int]], **edge_kw) -> NetworkGraph:
    coords = {nid: ll(*xy) for nid, xy in nodes.items()}
    edges = [NetEdge(u, v, haversine_m(coords[u].lat, coords[u].lon, coords[v].lat, coords[v].lon),
                     edge_kw.pop("highway", "path"), **edge_kw) for u, v in pairs]
    edge_kw.clear()
    return NetworkGraph(coords, edges)


# ---------- haversine ----------


def test_haversine_known_distances():
    assert haversine_m(0, 0, 0, 0) == 0
    assert haversine_m(0, 0, 0, 1) == pytest.approx(M_PER_DEG, abs=1)
    assert haversine_m(0, 0, 1, 0) == pytest.approx(M_PER_DEG, abs=1)
    # 对称性
    assert haversine_m(22.5, 114.0, 30.1, 118.8) == pytest.approx(haversine_m(30.1, 118.8, 22.5, 114.0))


# ---------- LocalFrame ----------


def test_frame_roundtrip_and_scale():
    frame = LocalFrame(NetworkGraph({}, []), LAT0, LON0)
    for x, y in [(0, 0), (1200, -800), (-20000, 15000), (5, 5)]:
        lat, lon = frame.to_latlon(x, y)
        assert frame.to_xy(lat, lon) == pytest.approx((x, y), abs=1e-6)
        assert (lat, lon) == pytest.approx(frame.to_latlon(*frame.to_xy(lat, lon)), abs=1e-12)
    # 向北 1 km → 纬度增加；向东 1 km → 经度增加
    assert frame.to_xy(LAT0 + 1000 / M_PER_DEG, LON0)[1] == pytest.approx(1000, abs=0.01)
    assert frame.to_xy(LAT0, LON0 + 1000 / (M_PER_DEG * math.cos(math.radians(LAT0))))[0] == pytest.approx(1000, abs=0.01)
    # 高纬度每经度米数按 cos 收缩：纬度 60° 时 1° 经度 ≈ 55.6 km
    high = LocalFrame(NetworkGraph({}, []), 60.0, 30.0)
    assert high.to_xy(60.0, 31.0)[0] == pytest.approx(M_PER_DEG * 0.5, rel=1e-3)


def test_frame_rejects_polar_origin_and_bad_cell():
    with pytest.raises(ValueError):
        LocalFrame(NetworkGraph({}, []), 86.0, 0.0)
    with pytest.raises(ValueError):
        LocalFrame(NetworkGraph({}, []), 0.0, 0.0, cell_m=0)


def test_point_on_edge():
    g = grid({0: (0, 0), 1: (200, 100)}, [(0, 1)])
    frame = LocalFrame(g, LAT0, LON0)
    assert frame.point_on_edge(0, 0.0) == pytest.approx((0, 0))
    assert frame.point_on_edge(0, 0.5) == pytest.approx((100, 50))
    assert frame.point_on_edge(0, 1.0) == pytest.approx((200, 100))


# ---------- NetworkGraph ----------


def test_graph_builds_adjacency_and_rejects_dangling_edge():
    g = grid({0: (0, 0), 1: (100, 0), 2: (100, 100), 3: (0, 100)}, [(0, 1), (1, 2), (2, 3), (3, 0)])
    assert g.adj == {0: [0, 3], 1: [0, 1], 2: [1, 2], 3: [2, 3]}
    # 自环只在起点登记一次
    loop = grid({0: (0, 0), 1: (50, 0)}, [(0, 0), (0, 1)])
    assert loop.adj[0] == [0, 1]
    coords = {0: ll(0, 0), 1: ll(100, 0)}
    with pytest.raises(ValueError):
        NetworkGraph(coords, [NetEdge(0, 7, 100.0, "path")])


def test_edge_climb_and_cost_factor():
    def edge(**kw) -> NetEdge:
        return NetEdge(0, 1, 100.0, kw.pop("highway", "path"), **kw)

    assert edge().cost_factor == 1.0
    assert edge(highway="residential").cost_factor == 1.4
    assert edge(highway="some_new_tag").cost_factor == 1.6
    assert not edge(sac_scale="demanding_mountain_hiking").climb  # T3 不算攀爬
    for climbing in (edge(sac_scale="alpine_hiking"), edge(via_ferrata=True), edge(highway="via_ferrata")):
        assert climbing.climb
        assert climbing.climb
    assert edge(sac_scale="alpine_hiking").cost_factor == pytest.approx(10.0)
    assert edge(highway="residential", via_ferrata=True).cost_factor == pytest.approx(14.0)


# ---------- snap ----------


def test_snap_interior_endpoint_and_miss():
    g = grid({0: (0, 0), 1: (200, 0)}, [(0, 1)])
    frame = LocalFrame(g, LAT0, LON0)
    mid = frame.snap(100, 30, 100)
    assert mid is not None and (mid.edge, mid.t, mid.dist) == (0, pytest.approx(0.5), pytest.approx(30))
    assert (mid.x, mid.y) == pytest.approx((100, 0))
    end = frame.snap(200, 0, 1)
    assert end is not None and end.t == 1 and end.dist == pytest.approx(0, abs=1e-6)
    assert frame.snap(100, 150, 100) is None  # 超出吸附半径
    assert frame.snap(100, 150, 151) is not None
    assert frame.snap(100, 0, -1) is None


def test_snap_picks_nearest_and_breaks_ties_deterministically():
    g = grid({0: (0, 0), 1: (200, 0), 2: (0, 100), 3: (200, 100)}, [(0, 1), (2, 3)])
    frame = LocalFrame(g, LAT0, LON0)
    assert frame.snap(100, 70, 500).edge == 1  # 距上边 30，近于下边
    tie = frame.snap(100, 50, 500)  # 两边等距：取边下标小者
    assert tie is not None and tie.edge == 0
    again = frame.snap(100, 50, 500)
    assert again == tie


def test_snap_crosses_cell_boundary():
    # 边位于 y=199（第 0 行格子），查询点 y=201（第 1 行格子）：仍能吸附到相邻格子的边
    g = grid({0: (0, 199), 1: (200, 199)}, [(0, 1)])
    frame = LocalFrame(g, LAT0, LON0)
    hit = frame.snap(100, 201, 5)
    assert hit is not None and hit.dist == pytest.approx(2)


def test_snap_ignores_dateline_jumping_edge():
    coords = {0: NetNode(LAT0, LON0 + 179), 1: NetNode(LAT0, LON0 - 179)}
    frame = LocalFrame(NetworkGraph(coords, [NetEdge(0, 1, 1.0, "path")]), LAT0, LON0)
    x, y = frame.node_xy[0]
    assert frame.snap(x, y, 10) is None  # 未入索引


def test_snap_indexes_edges_running_towards_negative_cells():
    # 回归：边从大格指向小格（坐标递减）时也必须入索引——否则真实路网约半数的边无法被吸附
    g = grid({0: (-212.1, 212.1), 1: (-300.0, 0.0), 2: (300, 300), 3: (100, 100)}, [(0, 1), (2, 3)])
    frame = LocalFrame(g, LAT0, LON0)
    for x1, y1, x2, y2 in [(-212.1, 212.1, -300.0, 0.0), (300, 300, 100, 100)]:
        hit = frame.snap((x1 + x2) / 2, (y1 + y2) / 2, 1)  # 边中点
        assert hit is not None and hit.dist == pytest.approx(0, abs=1e-6)


def test_snap_stub_penalty_prefers_through_edges():
    # 方形环路（所有节点度 2），底边中点 (100,0) 上接一条死路到 (100,40)
    g = grid({0: (0, 0), 1: (100, 0), 2: (200, 0), 3: (200, 200), 4: (0, 200), 5: (100, 40)},
             [(0, 1), (1, 2), (2, 3), (3, 4), (4, 0), (1, 5)])
    assert LocalFrame(g, LAT0, LON0).stub == [False, False, False, False, False, True]
    frame = LocalFrame(g, LAT0, LON0)
    near_stub = frame.snap(100, 42, 100)  # 不加惩罚：死路尖端最近（2 m）
    assert near_stub is not None and near_stub.edge == 5 and near_stub.dist == pytest.approx(2, abs=1e-6)
    through = frame.snap(100, 42, 100, stub_penalty=60)  # 惩罚 60 m：改吸通路（42 m）
    assert through is not None and through.edge in (0, 1) and through.dist == pytest.approx(42, abs=1e-6)
    # max_dist 按有效距离判定：死路 2+60 > 50 被排除，通路 42 ≤ 50 命中
    assert frame.snap(100, 42, 50, stub_penalty=60) is not None
    assert frame.snap(100, 42, 30, stub_penalty=60) is None


def test_snap_handles_zero_length_edge():
    g = grid({0: (300, 300), 1: (0, 0)}, [(0, 0), (0, 1)])
    frame = LocalFrame(g, LAT0, LON0)
    hit = frame.snap(300, 300, 1)
    assert hit is not None and hit.edge == 0 and hit.t == 0 and hit.dist == pytest.approx(0, abs=1e-6)
