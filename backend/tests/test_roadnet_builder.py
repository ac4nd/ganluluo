"""build_graph 纯函数性质：共享节点合并 / 不相交不连通 / 去重 / 确定性 / 边属性。"""
import pytest

from app.assistant.roadnet.builder import build_graph
from app.assistant.roadnet.overpass import RawWay
from app.assistant.shapefit.graph import NetNode, haversine_m


def _way(source: str, source_id: str, id_: int, pts: tuple[tuple[float, float], ...],
         highway: str = "path", name: str | None = None, sac_scale: str | None = None,
         via_ferrata: bool = False) -> RawWay:
    return RawWay(source=source, source_id=source_id, highway=highway, name=name,
                  sac_scale=sac_scale, via_ferrata=via_ferrata, points=pts, id=id_)


def test_shared_points_merge_into_one_node():
    a = _way("osm", "1", 1, ((0.000, 0.000), (0.001, 0.000)))
    b = _way("osm", "2", 2, ((0.001, 0.000), (0.002, 0.000)))  # 与 a 共享终点坐标
    g = build_graph([a, b])
    assert len(g.nodes) == 3
    assert len(g.edges) == 2
    e0, e1 = g.edges
    assert e0.v == e1.u  # 通过共享坐标连通
    assert sorted(g.adj) == sorted(g.nodes) == [0, 1, 2]


def test_geometric_crossing_without_shared_point_is_not_connected():
    a = _way("osm", "1", 1, ((0.000, 0.000), (0.002, 0.000)))  # 东西向
    b = _way("osm", "2", 2, ((0.001, -0.001), (0.001, 0.001)))  # 几何上穿过 a，但无共享节点
    g = build_graph([a, b])
    assert len(g.nodes) == 4 and len(g.edges) == 2
    e0, e1 = g.edges
    assert {e0.u, e0.v}.isdisjoint({e1.u, e1.v})  # 坐标不相交 → 不连通


def test_duplicate_undirected_edge_within_one_way_deduped():
    w = _way("osm", "1", 1, ((0.000, 0.000), (0.001, 0.000), (0.000, 0.000)))  # 原路折返
    g = build_graph([w])
    assert len(g.nodes) == 2 and len(g.edges) == 1  # (0,1) 与 (1,0) 是同一无向边
    assert sorted(i for lst in g.adj.values() for i in lst) == [0, 0]  # 无重复边，两登记各一次


def test_zero_length_pair_skipped():
    w = _way("osm", "1", 1, ((0.000, 0.000), (0.000, 0.000), (0.001, 0.000)))
    g = build_graph([w])
    assert len(g.nodes) == 2 and len(g.edges) == 1
    assert g.edges[0].length_m > 0


def test_node_ids_deterministic_and_sorted_way_order():
    w1 = _way("osm", "5", 5, ((0.000, 0.000), (0.001, 0.000)))
    w2 = _way("osm", "6", 6, ((0.001, 0.000), (0.002, 0.000)))
    g_rev = build_graph([w2, w1])  # 输入顺序打乱
    g_fwd = build_graph([w1, w2])
    assert g_rev.nodes == g_fwd.nodes  # (source, id) 升序处理 → 节点 id 与输入顺序无关
    assert g_rev.nodes[0] == NetNode(lat=0.000, lon=0.000)  # id=5 的 way 先编号
    assert g_rev.edges == g_fwd.edges


def test_track_processed_after_osm_and_ties_broken_by_source_id():
    t = _way("track", "9", 0, ((0.002, 0.000), (0.003, 0.000)))
    o = _way("osm", "1", 1, ((0.000, 0.000), (0.001, 0.000)))
    g = build_graph([t, o])
    assert g.nodes[0] == NetNode(lat=0.000, lon=0.000)  # "osm" < "track"
    t1 = _way("track", "1", 0, ((0.010, 0.000), (0.011, 0.000)))
    t2 = _way("track", "2", 0, ((0.012, 0.000), (0.013, 0.000)))
    g2 = build_graph([t2, t1])
    assert g2.nodes[0] == NetNode(lat=0.010, lon=0.000)  # 同 (source, id) 按 source_id 升序：t1 先编号


def test_edge_length_from_haversine():
    w = _way("osm", "1", 1, ((22.545, 114.05), (22.546, 114.051)))
    g = build_graph([w])
    assert g.edges[0].length_m == pytest.approx(haversine_m(22.545, 114.05, 22.546, 114.051))


def test_way_attributes_carried_onto_edge():
    w = _way("osm", "12345", 12345, ((0.000, 0.000), (0.001, 0.000)), highway="track",
             name="古道", sac_scale="demanding_alpine_hiking", via_ferrata=True)
    g = build_graph([w])
    e = g.edges[0]
    assert (e.highway, e.name) == ("track", "古道")
    assert (e.source, e.source_id) == ("osm", "12345")
    assert e.sac_scale == "demanding_alpine_hiking" and e.via_ferrata is True
    assert e.climb is True


def test_empty_ways_build_empty_graph():
    g = build_graph([])
    assert g.nodes == {} and g.edges == [] and g.adj == {}
