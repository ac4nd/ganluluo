"""RawWay 列表 → NetworkGraph：纯函数、确定性，数据源与拟合引擎之间的装配层。"""
from __future__ import annotations

from app.assistant.roadnet.overpass import RawWay
from app.assistant.shapefit.graph import NetEdge, NetNode, NetworkGraph, haversine_m


def build_graph(ways: list[RawWay]) -> NetworkGraph:
    """把原始路段装配成无向路网图（确定性）。

    - way 按 (source, id, source_id) 升序处理、点按序展开；节点 id 按坐标键
      `(lat, lon)` 首次出现顺序递增分配 → 同输入逐字节同输出；
    - OSM 共享节点坐标完全相同 → 相同 (lat, lon) 合并为同一节点（天然相交）；
      几何上相交但坐标不相交的 way 不连通（不做几何求交，交点归属由 OSM 数据决定）；
    - 相邻点对成边，length_m = haversine_m；`a == b` 跳过；
      同一 way 内重复无向边去重（不同 way 的平行边保留，等级属性可能不同）。
    """
    node_ids: dict[tuple[float, float], int] = {}
    nodes: dict[int, NetNode] = {}
    edges: list[NetEdge] = []
    for way in sorted(ways, key=lambda w: (w.source, w.id, w.source_id)):
        seen: set[tuple[int, int]] = set()  # 本 way 内已生成的无向边（min, max）
        prev: int | None = None
        for lat, lon in way.points:
            key = (lat, lon)
            nid = node_ids.get(key)
            if nid is None:
                nid = len(node_ids)
                node_ids[key] = nid
                nodes[nid] = NetNode(lat=lat, lon=lon)
            if prev is None or nid == prev:
                prev = nid
                continue
            edge_key = (min(prev, nid), max(prev, nid))
            if edge_key not in seen:
                seen.add(edge_key)
                edges.append(NetEdge(u=edge_key[0], v=edge_key[1],
                                     length_m=haversine_m(nodes[edge_key[0]].lat,
                                                          nodes[edge_key[0]].lon,
                                                          nodes[edge_key[1]].lat,
                                                          nodes[edge_key[1]].lon),
                                     highway=way.highway, name=way.name, source=way.source,
                                     source_id=way.source_id, sac_scale=way.sac_scale,
                                     via_ferrata=way.via_ferrata))
            prev = nid
    return NetworkGraph(nodes=nodes, edges=edges)
