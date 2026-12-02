"""路网寻路：LocalFrame 上两个吸附点之间的确定性 Dijkstra 最短路。

代价模型：边 i 的代价 = frame.edge_len[i] × edge.cost_factor × (1 + penalty[i])。
返回 Path.length_m 为本地欧氏几何长度（非代价）；首尾部分边按 t 截取。
确定性：堆键 (dist, node_id)、邻接按边下标序、严格小于才松弛。
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass
from itertools import pairwise

from app.assistant.shapefit.graph import LocalFrame, Snap

Bounds = tuple[float, float, float, float]  # (minx, miny, maxx, maxy)


@dataclass(frozen=True, slots=True)
class Path:
    """两点间沿路网的路径：折线点列（本地米制）+ 几何长度 + 途经边下标序。"""

    points: tuple[tuple[float, float], ...]
    length_m: float
    edges: tuple[int, ...]


def _edge_cost(frame: LocalFrame, idx: int, penalty: dict[int, float]) -> float:
    edge = frame.graph.edges[idx]
    return frame.edge_len[idx] * edge.cost_factor * (1.0 + penalty.get(idx, 0.0))


def _polyline(points: list[tuple[float, float]]) -> tuple[tuple[float, float], ...]:
    """合并相邻重复点（吸附点与节点坐标重合时），容差 1e-9 米，保持确定性。"""
    out = [points[0]]
    for p in points[1:]:
        if math.isclose(p[0], out[-1][0], abs_tol=1e-9) and math.isclose(p[1], out[-1][1], abs_tol=1e-9):
            continue
        out.append(p)
    return tuple(out)


def route(
    frame: LocalFrame,
    a: Snap,
    b: Snap,
    *,
    max_cost: float,
    penalty: dict[int, float] | None = None,
    bounds: Bounds | None = None,
    max_length_m: float | None = None,
) -> Path | None:
    """吸附点 a → b 沿路网的最短代价路径；超过 max_cost / max_length_m 或不可达返回 None。

    同边时比较沿边直达（|Δt|×代价）与绕网络路径，取代价小者（平局取沿边）。
    a == b（同边同 t）→ 单点零长路径。bounds 限制只展开界内节点（两端节点除外）。
    max_length_m 按当前最优代价路径的几何长度剪枝：代价含道路等级与偏离惩罚，
    "走了多远"必须用长度度量，不能用代价代替。这是搜索剪枝而非硬保证：只约束到
    节点的路径长度（含首段部分边），不含到达端的最后一段部分边，且只沿代价最优
    前缀度量——调用方若需要硬上限须对返回的 Path.length_m 再判一次。
    """
    pen = penalty if penalty is not None else {}
    if a.edge == b.edge and a.t == b.t:
        return Path(((a.x, a.y),), 0.0, ())
    graph = frame.graph
    ea, eb = graph.edges[a.edge], graph.edges[b.edge]
    cost_a = _edge_cost(frame, a.edge, pen)
    cost_b = _edge_cost(frame, b.edge, pen)
    same_edge = a.edge == b.edge
    along_cost = abs(b.t - a.t) * cost_a if same_edge else math.inf
    # 起点从 a 所在边的两端出网（t 恰为 0/1 时吸附点就是节点，两源之一距离为 0）
    sources: list[tuple[int, float, float]] = []  # (节点, 代价, 几何长度)
    if a.t < 1.0:
        sources.append((ea.u, a.t * cost_a, a.t * frame.edge_len[a.edge]))
    if a.t > 0.0:
        sources.append((ea.v, (1.0 - a.t) * cost_a, (1.0 - a.t) * frame.edge_len[a.edge]))
    # 到达：经 u_b 还需补 t_b×cost_b；经 v_b 还需补 (1−t_b)×cost_b（自环边取小者）
    arrivals: dict[int, float] = {}
    for nid, extra in ((eb.u, b.t * cost_b), (eb.v, (1.0 - b.t) * cost_b)):
        arrivals[nid] = min(arrivals[nid], extra) if nid in arrivals else extra
    endpoint_nodes = frozenset((ea.u, ea.v, eb.u, eb.v))
    dist: dict[int, float] = {}
    node_len: dict[int, float] = {}  # 节点 → 当前最优代价路径的几何长度
    prev: dict[int, tuple[int, int]] = {}  # node → (前驱节点, 途经边下标)
    heap: list[tuple[float, int]] = []
    for nid, d0, len0 in sources:
        if d0 <= max_cost and (nid not in dist or d0 < dist[nid]):
            dist[nid], node_len[nid] = d0, len0
            heap.append((d0, nid))
    heapq.heapify(heap)
    finalized: set[int] = set()
    best_arrival: tuple[float, int] | None = None  # (总代价, 到达节点) 平局取节点 id 小者
    while heap:
        d, nid = heapq.heappop(heap)
        if d > dist.get(nid, math.inf):
            continue  # 过期堆项
        finalized.add(nid)
        # 长度剪枝：到达该节点的路径已经太长，不再计入到达、也不再向外展开
        too_long = max_length_m is not None and node_len[nid] > max_length_m
        if too_long:
            continue
        if nid in arrivals:
            cand = (d + arrivals[nid], nid)
            if best_arrival is None or cand < best_arrival:
                best_arrival = cand
        if set(arrivals) <= finalized:
            break  # 所有到达节点均已最终化
        if bounds is not None and nid not in endpoint_nodes:
            minx, miny, maxx, maxy = bounds
            x, y = frame.node_xy[nid]
            if not (minx <= x <= maxx and miny <= y <= maxy):
                continue  # 界外节点只入达不展开（两端节点除外）
        for eidx in graph.adj[nid]:
            edge = graph.edges[eidx]
            other = edge.v if edge.u == nid else edge.u
            nd = d + _edge_cost(frame, eidx, pen)
            if nd > max_cost:
                continue
            if other not in dist or nd < dist[other]:
                dist[other] = nd
                node_len[other] = node_len[nid] + frame.edge_len[eidx]
                prev[other] = (nid, eidx)
                heapq.heappush(heap, (nd, other))
    net_cost = math.inf if best_arrival is None else best_arrival[0]
    # max_cost 可为 inf：不可达时 net_cost 也是 inf，必须单独判断"是否真的到达"
    net_ok = best_arrival is not None and net_cost <= max_cost
    direct = math.dist((a.x, a.y), (b.x, b.y))
    if same_edge and along_cost <= max_cost and along_cost <= net_cost \
            and (max_length_m is None or direct <= max_length_m):
        # 沿边直达不劣于绕网（平局取沿边）
        return Path(((a.x, a.y), (b.x, b.y)), direct, (a.edge,))
    if not net_ok:
        return None
    assert best_arrival is not None  # 供 mypy 收窄
    arrival_node = best_arrival[1]
    node_path = [arrival_node]
    edge_path: list[int] = []
    node = arrival_node
    while node in prev:
        prev_node, eidx = prev[node]
        edge_path.append(eidx)
        node_path.append(prev_node)
        node = prev_node
    root = node  # prev 链的根：必为 u_a 或 v_a（两者是仅有、可能带 prev 的起点）
    node_path.reverse()
    edge_path.reverse()
    points = [(a.x, a.y)] + [frame.node_xy[nid] for nid in node_path] + [(b.x, b.y)]
    length = sum(math.dist(p, q) for p, q in pairwise(points))
    # 首段：A 沿 a 边走到链根（root=u_a 需 a.t>0 才有位移；root=v_a 需 a.t<1）
    first = a.edge if (root == ea.u and a.t > 0.0) or (root == ea.v and a.t < 1.0) else -1
    # 末段：到达节点沿 b 边走到 B（经 u_b 需 b.t>0；经 v_b 需 b.t<1）
    last = b.edge if (arrival_node == eb.u and b.t > 0.0) or (arrival_node == eb.v and b.t < 1.0) else -1
    edges = ((first,) if first >= 0 else ()) + tuple(edge_path) \
        + ((last,) if last >= 0 else ())
    return Path(_polyline(points), length, edges)
