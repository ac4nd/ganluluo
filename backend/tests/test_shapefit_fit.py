"""拟合引擎端到端测试：网格路网上的爱心、放置半径、 viability/质量门、平移回退、
攀爬标注与错误码。全部离线、确定性。"""
import json
import math

import pytest

from app.assistant.shapefit.fit import (
    FitConfig,
    ShapeFitError,
    _build_loop,
    _choose_entry,
    _fit_ratio,
    _route_access,
    _route_gap,
    _score,
    _select_best,
    _snap_anchors,
    fit_shape,
    fit_shape_by_name,
)
from app.assistant.shapefit.graph import (
    EARTH_R_M,
    LocalFrame,
    NetEdge,
    NetNode,
    NetworkGraph,
    Snap,
    haversine_m,
)
from app.assistant.shapes import build_shape

LAT0, LON0 = 22.5, 114.0
M_PER_DEG = math.radians(1.0) * EARTH_R_M
START = (LAT0, LON0)


def ll(x: float, y: float) -> NetNode:
    """本地米制坐标 → 节点（与 LocalFrame 同一套等距圆柱公式）。"""
    return NetNode(LAT0 + y / M_PER_DEG, LON0 + x / (M_PER_DEG * math.cos(math.radians(LAT0))))


def grid_graph(n: int, spacing: float, cx: float = 0.0, cy: float = 0.0, **edge_kw) -> NetworkGraph:
    """以本地坐标 (cx, cy) 为中心的 n×n 正交网格路网（相邻节点成无向边）。"""
    half = (n - 1) / 2
    coords: dict[int, NetNode] = {}
    for j in range(n):
        for i in range(n):
            coords[j * n + i] = ll(cx + (i - half) * spacing, cy + (j - half) * spacing)
    edges = []
    for j in range(n):
        for i in range(n):
            nid = j * n + i
            for dx, dy in ((1, 0), (0, 1)):  # 右邻与上邻
                other = (j + dy) * n + (i + dx)
                if i + dx < n and j + dy < n:
                    edges.append(NetEdge(
                        nid, other, spacing, edge_kw.get("highway", "path"),
                        name=edge_kw.get("name"), source=edge_kw.get("source", "osm"),
                        sac_scale=edge_kw.get("sac_scale"), via_ferrata=edge_kw.get("via_ferrata", False),
                    ))
    edge_kw.clear()
    return NetworkGraph(coords, edges)


def mark_climb_box(g: NetworkGraph, x0: float, x1: float, y0: float, y1: float) -> NetworkGraph:
    """把中点落在本地坐标盒内的边标为 SAC T4（alpine_hiking）。"""
    frame = LocalFrame(g, LAT0, LON0)
    edges = []
    for idx, e in enumerate(g.edges):
        mx, my = frame.point_on_edge(idx, 0.5)
        if x0 <= mx <= x1 and y0 <= my <= y1:
            e = NetEdge(e.u, e.v, e.length_m, e.highway, name=e.name, source=e.source,
                        source_id=e.source_id, sac_scale="alpine_hiking", via_ferrata=e.via_ferrata)
        edges.append(e)
    return NetworkGraph(dict(g.nodes), edges)


def remove_edges_box(g: NetworkGraph, x0: float, x1: float, y0: float, y1: float) -> NetworkGraph:
    """删掉中点落在本地坐标盒内的边（制造无路区）。"""
    frame = LocalFrame(g, LAT0, LON0)
    kept = []
    for idx, e in enumerate(g.edges):
        mx, my = frame.point_on_edge(idx, 0.5)
        if x0 <= mx <= x1 and y0 <= my <= y1:
            continue
        kept.append(e)
    return NetworkGraph(dict(g.nodes), kept)


def ring_graph(radius_m: float, sides: int = 16, **edge_kw) -> NetworkGraph:
    """半径 radius_m 的正多边形环路（中心在 LocalFrame 原点）。"""
    coords = {i: ll(radius_m * math.cos(2 * math.pi * i / sides),
                    radius_m * math.sin(2 * math.pi * i / sides)) for i in range(sides)}
    chord = 2.0 * radius_m * math.sin(math.pi / sides)
    edges = [NetEdge(i, (i + 1) % sides, chord, edge_kw.get("highway", "path"),
                     name=edge_kw.get("name"), sac_scale=edge_kw.get("sac_scale"),
                     via_ferrata=edge_kw.get("via_ferrata", False)) for i in range(sides)]
    edge_kw.clear()
    return NetworkGraph(coords, edges)


def two_patches(patch_n: int = 9, spacing: float = 60.0,
                centers=((-700.0, 200.0), (700.0, 200.0))) -> NetworkGraph:
    """两个互不连通的小方格路网（模拟稀疏路网）。"""
    coords: dict[int, NetNode] = {}
    edges: list[NetEdge] = []
    nid = 0
    for cx, cy in centers:
        half = (patch_n - 1) / 2
        ids: dict[tuple[int, int], int] = {}
        for j in range(patch_n):
            for i in range(patch_n):
                ids[(i, j)] = nid
                coords[nid] = ll(cx + (i - half) * spacing, cy + (j - half) * spacing)
                nid += 1
        for j in range(patch_n):
            for i in range(patch_n):
                for dx, dy in ((1, 0), (0, 1)):
                    if i + dx < patch_n and j + dy < patch_n:
                        edges.append(NetEdge(ids[(i, j)], ids[(i + dx, j + dy)], spacing, "path"))
    return NetworkGraph(coords, edges)


def far_grid_with_road() -> NetworkGraph:
    """41×41 网格中心在 (0, −1150)（覆盖平移后任意旋转的心形全貌），一条 x=0 的
    短道路把起点接过去。"""
    g = grid_graph(41, 50.0, cy=-1150.0)
    coords = dict(g.nodes)
    edges = list(g.edges)
    grid_top_center = 40 * 41 + 20  # 网格最上行中央节点 (0, −150)
    nid = max(coords) + 1
    prev = nid
    coords[nid] = ll(0.0, 0.0)  # 起点处的道路端点
    for k in range(1, 4):  # y = −50 … −150
        nid += 1
        coords[nid] = ll(0.0, -50.0 * k)
        edges.append(NetEdge(prev, nid, 50.0, "path"))
        prev = nid
    edges.append(NetEdge(prev, grid_top_center, 50.0, "path"))  # 接入网格
    return NetworkGraph(coords, edges)


def loop_segments(fit) -> list:
    return [s for s in fit.segments if s.kind != "access"]


@pytest.fixture(scope="module")
def heart_fit():
    """50×50 网格（2500 节点）上的爱心拟合：多测共享一次计算。"""
    g = grid_graph(50, 50.0)
    return fit_shape(build_shape("heart"), g, START, shape="heart")


# ---------- 配置与放置半径 ----------


def test_fit_config_defaults():
    cfg = FitConfig()
    assert cfg.rotations == 12 and cfg.top_k == 4
    assert cfg.scales == (1.0, 0.8, 1.33)  # 请求尺寸上下各一档；请求尺寸由打分偏好保护
    assert cfg.snap_ratio == 0.35 and cfg.simplify_ratio == 0.04 and cfg.outline_penalty == 2.0
    assert cfg.max_anchor_spacing_ratio == 0.35
    assert cfg.stub_penalty_ratio == 0.3
    assert cfg.similarity_scale_ratio == 0.25
    assert cfg.max_miss_ratio == 0.1 and cfg.max_mean_snap_ratio == 0.15
    assert cfg.shift_ratio == 1.25
    assert cfg.min_similarity == 0.6 and cfg.max_connector_ratio == 0.15 and cfg.max_detour == 2.2
    assert cfg.fit_tolerance_ratio == 0.15 and cfg.min_fit_ratio == 0.8
    assert cfg.max_routed == 10


def test_fit_reports_placed_radius(heart_fit):
    fit = heart_fit
    assert fit.radius_m in {600.0, 480.0, 798.0}  # = 默认请求半径 600 × scales 之一
    rmax = max(haversine_m(fit.center[0], fit.center[1], p[0], p[1]) for p in fit.outline)
    assert rmax == pytest.approx(fit.radius_m, rel=0.02)  # 轮廓最远点即放置半径


def test_fit_radius_500_only_scales_from_config():
    fit = fit_shape_by_name("circle", grid_graph(30, 60.0), START, radius_m=500.0)
    assert fit.radius_m in {500.0, 400.0, 665.0}  # 500 × 默认 scales (1.0, 0.8, 1.33) 之一
    rmax = max(haversine_m(fit.center[0], fit.center[1], p[0], p[1]) for p in fit.outline)
    assert rmax == pytest.approx(fit.radius_m, rel=0.02)


def test_route_acceptance_is_geometric_not_cost():
    """接受与否只看几何长度：桥接 U 形（直距 100，沿路 330 = 3.3×）——
    锚点间（≤3.5×）放行，起点接驳（≤3×）拒绝；代价再高也不影响判定。"""
    coords = {0: ll(0.0, 0.0), 1: ll(0.0, -115.0), 2: ll(100.0, -115.0), 3: ll(100.0, 0.0)}
    edges = [NetEdge(0, 1, 115.0, "primary"), NetEdge(1, 2, 100.0, "primary"),
             NetEdge(2, 3, 115.0, "primary")]  # primary：代价系数 2.4，代价远超长度
    frame = LocalFrame(NetworkGraph(coords, edges), LAT0, LON0)
    a, b = frame.snap(0.0, 0.0, 5.0), frame.snap(100.0, 0.0, 5.0)
    assert a is not None and b is not None
    gap = _route_gap(frame, a, b, penalty={0: 5.0, 1: 5.0, 2: 5.0}, bounds=None)
    assert gap is not None and gap.length_m == pytest.approx(330.0)
    assert _route_access(frame, a, b) is None


# ---------- 打分公式 / 贴合率 / 几何守卫 / 环构建 / 入口选择（单元） ----------


def test_score_formula_terms():
    base = {"similarity": 0.8, "detour_ratio": 1.2, "connector_ratio": 0.0, "dropped_ratio": 0.0,
            "scale": 1.0, "fit_ratio": 1.0, "shift_distance": 0.0, "radius_m": 800.0}
    assert _score(**base) == pytest.approx(0.8)
    assert _score(**{**base, "detour_ratio": 1.3}) == pytest.approx(0.8)  # 门槛内不罚
    assert _score(**{**base, "detour_ratio": 1.8}) == pytest.approx(0.8 - 0.5 * 0.5)
    assert _score(**{**base, "connector_ratio": 0.2}) == pytest.approx(0.8 - 0.6 * 0.2)
    assert _score(**{**base, "dropped_ratio": 0.1}) == pytest.approx(0.8 - 0.05 * 0.1)
    assert _score(**{**base, "scale": 0.8}) == pytest.approx(0.8 - 0.3 * 0.2)
    assert _score(**{**base, "scale": 1.33}) == pytest.approx(0.8 - 0.3 * 0.33)
    assert _score(**{**base, "fit_ratio": 0.8}) == pytest.approx(0.8 - 0.5 * 0.2)
    assert _score(**{**base, "shift_distance": 1000.0}) == pytest.approx(0.8 - 0.05 * (1000.0 / 800.0))


def test_fit_ratio_helper_hand_computed():
    outline = [(0.0, 0.0), (50.0, 0.0), (100.0, 0.0), (100.0, 50.0),
               (100.0, 100.0), (50.0, 100.0), (0.0, 100.0), (0.0, 50.0)]
    assert _fit_ratio(outline, outline, 15.0) == pytest.approx(1.0)
    # 右边整体右移 30：右边中点 (100,50) 距 walked 折线 30 > 15 → 7/8
    # （(100,0)/(100,100) 仍落在加宽后的底/顶边上）
    walked = [(0.0, 0.0), (130.0, 0.0), (130.0, 100.0), (0.0, 100.0)]
    assert _fit_ratio(outline, walked, 15.0) == pytest.approx(0.875)
    # 完全走不到 → 0
    assert _fit_ratio(outline, [(300.0, 300.0), (400.0, 300.0), (400.0, 400.0), (300.0, 400.0)],
                      15.0) == 0.0
    assert _fit_ratio(outline, [], 15.0) == 0.0  # 没有可行走折线 → 0


def _u_network() -> LocalFrame:
    """U 形步道：两端直距 100，沿 U 走 450（footway，factor 1.0 → 代价=长度）。"""
    coords = {0: ll(0.0, 0.0), 1: ll(0.0, -175.0), 2: ll(100.0, -175.0), 3: ll(100.0, 0.0)}
    edges = [NetEdge(0, 1, 175.0, "footway"), NetEdge(1, 2, 100.0, "footway"),
             NetEdge(2, 3, 175.0, "footway")]
    return LocalFrame(NetworkGraph(coords, edges), LAT0, LON0)


def test_route_gap_geometric_guard_rejects_long_detour():
    frame = _u_network()
    a = frame.snap(0.0, 0.0, 5.0)
    b = frame.snap(100.0, 0.0, 5.0)
    assert a is not None and b is not None
    straight = math.dist((a.x, a.y), (b.x, b.y))
    assert straight == pytest.approx(100.0)
    # 沿 U 走 450 = 4.5 × 直距，超过锚点间 3.5× 的几何上限：拒绝
    assert _route_gap(frame, a, b, penalty={}, bounds=None) is None
    # 直路对照：两条守卫都放行
    coords = {0: ll(0.0, 500.0), 1: ll(100.0, 500.0)}
    straight_frame = LocalFrame(NetworkGraph(coords, [NetEdge(0, 1, 100.0, "footway")]), LAT0, LON0)
    c = straight_frame.snap(0.0, 500.0, 5.0)
    d = straight_frame.snap(100.0, 500.0, 5.0)
    p = _route_gap(straight_frame, c, d, penalty={}, bounds=None)
    assert p is not None and p.length_m == pytest.approx(100.0)


def test_route_access_geometric_guard():
    frame = _u_network()
    a = frame.snap(0.0, 0.0, 5.0)
    b = frame.snap(100.0, 0.0, 5.0)
    # 沿 U 走 450 = 4.5 × 直距，超过接驳 3× 的几何上限：拒绝
    assert _route_access(frame, a, b) is None


def _square_plus_fragment() -> LocalFrame:
    """主环（300 方块）+ 一条孤立碎片边 (150,-60)-(150,-120)。"""
    coords = {0: ll(0.0, 0.0), 1: ll(300.0, 0.0), 2: ll(300.0, 300.0), 3: ll(0.0, 300.0),
              4: ll(150.0, -60.0), 5: ll(150.0, -120.0)}
    edges = [NetEdge(0, 1, 300.0, "path"), NetEdge(1, 2, 300.0, "path"),
             NetEdge(2, 3, 300.0, "path"), NetEdge(3, 0, 300.0, "path"),
             NetEdge(4, 5, 60.0, "path")]  # 孤立碎片（与主环不连通）
    return LocalFrame(NetworkGraph(coords, edges), LAT0, LON0)


def _snap_on(frame: LocalFrame, edge: int, t: float, dist: float) -> Snap:
    x, y = frame.point_on_edge(edge, t)
    return Snap(edge=edge, t=t, x=x, y=y, dist=dist)


def test_build_loop_drops_unroutable_anchor_without_connector():
    frame = _square_plus_fragment()
    # 环序：碎片锚点（dist 60，最大）夹在方块边中点锚点（dist 10）之间
    snaps = [
        _snap_on(frame, 4, 0.25, 60.0),   # 碎片锚点：与两侧都无法连通
        _snap_on(frame, 1, 0.5, 10.0),
        _snap_on(frame, 2, 0.5, 10.0),
        _snap_on(frame, 3, 0.5, 10.0),
        _snap_on(frame, 0, 0.5, 10.0),
    ]
    order, outcomes, dropped = _build_loop(frame, [0, 1, 2, 3, 4], snaps, {}, None, False)
    connectors = [o for o in outcomes if o is not None and o.path is None]
    assert dropped == 1  # 只丢碎片锚点（snap 距离最大者）
    assert 0 not in order
    assert not connectors  # 环还能缩：绝不出现直线连接
    assert len(outcomes) == 4 and all(o is not None and o.path is not None for o in outcomes)


def test_build_loop_connector_only_at_ring_three():
    # 单图双组件：主方块 + 远端一条边；环序交替 → 跨组件 gap 全部失败。
    # ring 4：第一个失败 gap 丢锚点（4→3）；ring 3 上剩余跨组件 gap 只能出 connector。
    coords = {0: ll(0.0, 0.0), 1: ll(300.0, 0.0), 2: ll(300.0, 300.0), 3: ll(0.0, 300.0),
              4: ll(0.0, 800.0), 5: ll(200.0, 800.0)}
    edges = [NetEdge(0, 1, 300.0, "path"), NetEdge(1, 2, 300.0, "path"),
             NetEdge(2, 3, 300.0, "path"), NetEdge(3, 0, 300.0, "path"),
             NetEdge(4, 5, 200.0, "path")]
    frame = LocalFrame(NetworkGraph(coords, edges), LAT0, LON0)
    snaps = [
        _snap_on(frame, 0, 0.25, 5.0),  # 主环南边左
        _snap_on(frame, 4, 0.25, 5.0),  # 远端组件左
        _snap_on(frame, 0, 0.75, 5.0),  # 主环南边右
        _snap_on(frame, 4, 0.75, 5.0),  # 远端组件右
    ]
    order, outcomes, dropped = _build_loop(frame, [0, 1, 2, 3], snaps, {}, None, False)
    connectors = [o for o in outcomes if o is not None and o.path is None]
    assert dropped == 1  # ring 4 → 3
    assert len(order) == 3
    assert len(connectors) == 2  # 环只剩 3 个锚点时的两个跨组件 gap：直线连接是最后手段
    assert all(o is not None for o in outcomes)


def test_choose_entry_prefers_route_close_anchor():
    # 竖路 (0,0)→(0,-800)；东侧孤立路 (300,0)-(500,0) 与之不连通
    coords = {0: ll(0.0, 0.0), 1: ll(0.0, -800.0), 2: ll(300.0, 0.0), 3: ll(500.0, 0.0)}
    edges = [NetEdge(0, 1, 800.0, "footway"), NetEdge(2, 3, 200.0, "path")]
    frame = LocalFrame(NetworkGraph(coords, edges), LAT0, LON0)
    start_snap = _snap_on(frame, 0, 0.0, 0.0)
    ring = [0, 1]
    snaps = [
        _snap_on(frame, 1, 0.25, 350.0),  # 直距更近（350）但不可达（孤立组件）
        _snap_on(frame, 0, 0.5, 400.0),   # 直距更远但路由 400 m 即达
    ]
    entry, path = _choose_entry(frame, start_snap, ring, snaps)
    assert entry == 1  # 按路由长度选，不按直距
    assert path is not None and path.length_m == pytest.approx(400.0, rel=1e-3)


def test_choose_entry_falls_back_to_straight_nearest():
    coords = {0: ll(0.0, 0.0), 1: ll(0.0, -800.0), 2: ll(300.0, 0.0), 3: ll(500.0, 0.0)}
    edges = [NetEdge(0, 1, 800.0, "footway"), NetEdge(2, 3, 200.0, "path")]
    frame = LocalFrame(NetworkGraph(coords, edges), LAT0, LON0)
    start_snap = _snap_on(frame, 0, 0.0, 0.0)
    ring = [0, 1]
    snaps = [
        _snap_on(frame, 1, 0.25, 350.0),  # 两个锚点都在孤立组件上：全不可达
        _snap_on(frame, 1, 0.75, 400.0),
    ]
    entry, path = _choose_entry(frame, start_snap, ring, snaps)
    assert entry == 0  # 回退直距最近者
    assert path is None  # 交给既有接驳逻辑（走不通则出 connector）


# ---------- 网格路网上的爱心 ----------


def test_fit_heart_on_fine_grid(heart_fit):
    fit = heart_fit
    assert 0.0 <= fit.similarity <= 1.0
    assert fit.similarity >= 0.75  # 严格公式（÷0.25R）下细网格仍应高分
    assert fit.connector_km == 0.0  # 细网格无需直线连接
    loop = loop_segments(fit)
    assert len(loop) >= 3
    assert loop[0].points[0] == pytest.approx(loop[-1].points[-1], abs=1e-6)  # 环闭合
    assert all(s.kind == "road" for s in loop)  # 网格边均为 osm/path
    assert fit.loop_km > 1.0
    assert fit.total_km == pytest.approx(fit.loop_km + fit.access_km, abs=1e-9)
    assert 0.0 < fit.detour_ratio < 2.2  # 质量门内
    assert not any("直线" in w for w in fit.warnings)
    assert not fit.has_climb and fit.climb_segments == 0
    assert fit.rotation_deg in {30.0 * k for k in range(12)}
    assert fit.shape == "heart" and fit.start_mode == "center"
    assert fit.center == pytest.approx(START, abs=1e-9)  # 未触发平移：中心即起点
    assert not any("平移" in w for w in fit.warnings)
    assert fit.anchors_total >= 20  # densify 后长边有中间锚点
    assert 0.7 <= fit.fit_ratio <= 1.0  # 质量门：轮廓至少七成被真正走到


def test_fit_heart_deterministic():
    g = grid_graph(50, 50.0)
    fit1 = fit_shape(build_shape("heart"), g, START, shape="heart")
    g2 = grid_graph(50, 50.0)
    fit2 = fit_shape(build_shape("heart"), g2, START, shape="heart")
    assert fit1 == fit2  # 同输入逐字段相等


# ---------- 锚点加密：长直边被中间锚点约束 ----------


def test_fit_rect_long_sides_tracked_via_dense_anchors():
    g = grid_graph(50, 50.0)
    fit = fit_shape_by_name("rect", g, START, radius_m=800.0)
    assert fit.connector_km == 0.0
    assert fit.anchors_total >= 12  # 长边被 densify 出中间锚点
    assert fit.similarity >= 0.6  # 长边不再失控游走


# ---------- edge 模式 ----------


def test_fit_edge_mode_first_anchor_at_start():
    g = grid_graph(50, 50.0)
    fit = fit_shape(build_shape("heart"), g, START, start_mode="edge", shape="heart")
    assert fit.start_mode == "edge"
    assert fit.outline[0] == START  # 轮廓首点精确落在起点
    loop = loop_segments(fit)
    first = loop[0].points[0]
    dist_m = haversine_m(first[0], first[1], START[0], START[1])
    assert dist_m <= 0.35 * 800.0  # 首锚点吸附距离上限（scale ≤ 1）


# ---------- 死路惩罚布线 ----------


def test_snap_anchors_prefers_through_road_over_stub():
    # 主路 (−500,0)→(200,0)→(500,0)；死路从 (200,0) 伸向 (250,100)
    coords = {0: ll(-500.0, 0.0), 1: ll(200.0, 0.0), 2: ll(500.0, 0.0), 3: ll(250.0, 100.0)}
    edges = [NetEdge(0, 1, 700.0, "path"), NetEdge(1, 2, 300.0, "path"), NetEdge(2, 3, 141.0, "path")]
    frame = LocalFrame(NetworkGraph(coords, edges), LAT0, LON0)
    assert frame.stub == [True, False, True]  # 两端死路、中间贯通
    anchors = [(260.0, 110.0)]
    hit_plain = _snap_anchors(frame, anchors, 200.0, 0.0)[0]
    assert hit_plain is not None and hit_plain.edge == 2  # 无惩罚：吸到更近的死路尖
    hit = _snap_anchors(frame, anchors, 200.0, 100.0)[0]
    assert hit is not None and hit.edge == 1  # 惩罚后：吸到贯通边（14+100 > 110）
    assert hit.dist == pytest.approx(110.0, abs=1e-6)  # Snap.dist 仍是真实几何距离


# ---------- viability / 质量门 ----------


def test_fit_failed_when_no_anchor_snaps():
    # 矩形轮廓质心到轮廓最近距离 0.5R > 吸附半径 0.35R：任何尺度/平移都无法吸附
    g = grid_graph(3, 10.0)  # 起点近处只有一小块路网
    with pytest.raises(ShapeFitError) as exc:
        fit_shape(build_shape("rect"), g, START, radius_m=800.0)
    assert exc.value.code == "FIT_FAILED"
    assert "大片区域" in str(exc.value)  # 语义：该位置不可行，而非质量不足


def test_fit_low_quality_when_quality_below_threshold():
    # 细网格本可贴合（sim ≈ 0.9）：抬高相似度门槛后必须拒绝而不是硬给结果
    g = grid_graph(30, 60.0)
    with pytest.raises(ShapeFitError) as exc:
        fit_shape(build_shape("heart"), g, START, radius_m=800.0, shape="heart",
                  config=FitConfig(min_similarity=0.99))
    assert exc.value.code == "LOW_QUALITY"
    assert "太稀疏" in str(exc.value)


def test_fit_error_is_runtime_error_with_code():
    err = ShapeFitError("LOW_QUALITY", "附近路网太稀疏")
    assert isinstance(err, RuntimeError)
    assert err.code == "LOW_QUALITY"


def test_fit_disconnected_patches_raise_without_garbage():
    # 两块互不连通的小路网：任何放置（含平移）都无法覆盖 ≥90% 锚点 → 不返回垃圾环
    g = two_patches()
    with pytest.raises(ShapeFitError) as exc:
        fit_shape_by_name("heart", g, START, radius_m=800.0)
    assert exc.value.code == "FIT_FAILED"


def test_fit_connectors_remain_honest_when_gates_loosened():
    # 放宽 viability 与质量门（含贴合率）：偏离/直线连接照常产出并如实告警
    g = two_patches()
    cfg = FitConfig(max_miss_ratio=1.0, max_mean_snap_ratio=100.0, min_similarity=0.0,
                    max_connector_ratio=1.0, max_detour=99.0, min_fit_ratio=0.0)
    fit = fit_shape_by_name("heart", g, START, radius_m=800.0, config=cfg)
    assert 0.0 <= fit.fit_ratio <= 1.0
    assert any("没有可通行道路" in w for w in fit.warnings)  # 丢锚点的新文案
    assert not fit.has_climb


# ---------- 丢锚点优先、直线连接是最后手段 ----------


def grid_with_hole_and_fragment() -> NetworkGraph:
    """细网格挖洞（轮廓尖端附近无路）+ 洞内放一小块孤立三角形步道（无死路，
    不触发死路惩罚）：尖端锚点吸到它（距 70 m，比其他锚点都远），它的 gap
    无法连通 → 应被丢弃而不是出直线连接。"""
    g = remove_edges_box(grid_graph(50, 50.0), -250.0, 250.0, -1100.0, -600.0)
    coords = dict(g.nodes)
    nid = max(coords) + 1
    coords[nid] = ll(0.0, -870.0)
    coords[nid + 1] = ll(30.0, -920.0)
    coords[nid + 2] = ll(-30.0, -920.0)
    edges = list(g.edges) + [NetEdge(nid, nid + 1, 60.0, "footway"),
                             NetEdge(nid + 1, nid + 2, 60.0, "footway"),
                             NetEdge(nid + 2, nid, 60.0, "footway")]
    return NetworkGraph(coords, edges)


def test_fit_drops_unroutable_anchor_instead_of_connector():
    # 固定放置（rot 0、scale 1.0）让尖端正好落进洞里、吸到孤立碎片上
    cfg = FitConfig(scales=(1.0,), rotations=1)
    fit = fit_shape(build_shape("heart"), grid_with_hole_and_fragment(), START,
                    radius_m=800.0, shape="heart", config=cfg)
    assert fit.radius_m == pytest.approx(800.0) and fit.rotation_deg == 0.0
    assert fit.connector_km == 0.0  # 环能缩就缩：不出直线连接
    assert fit.anchors_dropped >= 1  # 无法连通的锚点被丢弃
    assert any("没有可通行道路" in w for w in fit.warnings)
    loop = loop_segments(fit)
    assert loop[0].points[0] == pytest.approx(loop[-1].points[-1], abs=1e-6)  # 仍闭合


# ---------- 贴合率门与扫描预算 ----------


def test_fit_low_quality_when_fit_ratio_below_gate():
    # 洞里那段的轮廓走不到（实测 fit_ratio ≈ 0.951）：抬高门槛后必须拒绝
    with pytest.raises(ShapeFitError) as exc:
        fit_shape(build_shape("heart"), grid_with_hole_and_fragment(), START, radius_m=800.0,
                  shape="heart", config=FitConfig(scales=(1.0,), rotations=1, min_fit_ratio=0.97))
    assert exc.value.code == "LOW_QUALITY"


def test_select_best_bounds_routed_count():
    # 懒扫描预算：最多寻路 max_routed 个候选；top_k 内取最优，全灭后首个达标即停
    viable = list(range(9))  # 候选占位对象，accept 用下标判断
    probe: list[int] = []

    def accept(item: int):
        probe.append(item)
        if item in (0, 1, 2, 6):  # 0-2 是预分 top4 且达标；6 在更远处达标
            return (float(item), item)
        return None

    # top4 全达标：只路由前 4 个并取其中最优（0-2 达标，最优是 2）
    best, routed = _select_best(viable, accept, top_k=4, max_routed=10)
    assert routed == 4 and probe == [0, 1, 2, 3]
    assert best == (2.0, 2)
    # top4 全灭、第 6 个达标：懒扫描到它即停
    probe.clear()

    def accept_late(item: int):
        probe.append(item)
        return (6.0, item) if item == 6 else None

    best, routed = _select_best(viable, accept_late, top_k=4, max_routed=10)
    assert routed == 7 and probe == [0, 1, 2, 3, 4, 5, 6]
    assert best == (6.0, 6)
    # 预算封顶：max_routed=2 时永远够不到第 6 个
    probe.clear()
    best, routed = _select_best(viable, accept_late, top_k=4, max_routed=2)
    assert routed == 2 and probe == [0, 1] and best is None


# ---------- 平移回退 ----------


def test_fit_shifts_to_network_far_from_start():
    g = far_grid_with_road()
    fit = fit_shape_by_name("heart", g, START, radius_m=800.0)
    assert fit.similarity >= 0.5  # 质量门内
    d = haversine_m(START[0], START[1], fit.center[0], fit.center[1])
    assert d > 500.0  # 中心已移离起点
    assert any("平移" in w for w in fit.warnings)
    assert fit.access_km > 0.0  # 接驳段把起点连到环上
    assert fit.connector_km == 0.0


# ---------- 攀爬标注 ----------


def test_fit_avoids_climb_edges_when_alternative_exists():
    # 攀爬带放在轮廓内部的窄条（|x|≤80, y∈[−700,−100]）：轮廓不经过它，但横穿
    # 心形内部的捷径会撞上它——环应留在干净的轮廓路径上
    g = mark_climb_box(grid_graph(40, 60.0), -80.0, 80.0, -700.0, -100.0)
    fit = fit_shape(build_shape("heart"), g, START, shape="heart")
    assert not fit.has_climb  # 有干净的替代路径：绝不动攀爬边
    assert fit.climb_segments == 0
    assert fit.similarity >= 0.5  # 质量门内


def test_fit_unavoidable_climb_is_flagged():
    g = ring_graph(300.0, sides=16, sac_scale="alpine_hiking")
    fit = fit_shape(build_shape("circle"), g, START, radius_m=300.0, shape="circle")
    assert fit.has_climb
    assert fit.climb_segments == len(fit.segments)  # 全网攀爬：每段都标注
    assert all(s.climb for s in fit.segments)
    loop = loop_segments(fit)
    assert loop
    assert all("SAC alpine_hiking" in s.climb_notes for s in loop)
    assert all(s.labels == ("path",) for s in loop)  # 边无名 → 用 highway
    assert fit.similarity >= 0.8  # 16 边形 ≈ 圆（严格公式下仍有高分）


# ---------- 错误码 ----------


def test_fit_empty_graph_raises_empty_network():
    with pytest.raises(ShapeFitError) as exc:
        fit_shape(build_shape("heart"), NetworkGraph({}, []), START)
    assert exc.value.code == "EMPTY_NETWORK"


def test_fit_no_network_near_start_raises():
    g = grid_graph(10, 50.0)  # 平移到 2500 m 外的孤立网格
    coords = {nid: NetNode(n.lat + 2500.0 / M_PER_DEG, n.lon) for nid, n in g.nodes.items()}
    g = NetworkGraph(coords, list(g.edges))
    with pytest.raises(ShapeFitError) as exc:
        fit_shape(build_shape("heart"), g, START)
    assert exc.value.code == "NO_NETWORK_NEAR_START"


# ---------- 序列化与便利函数 ----------


def test_fit_to_dict_json_round_trip(heart_fit):
    d = heart_fit.to_dict()
    assert json.loads(json.dumps(d)) == d  # JSON 序列化往返无损
    expected_keys = {
        "shape", "radius_m", "rotation_deg", "start_mode", "segments", "outline", "start",
        "loop_km", "access_km", "total_km", "similarity", "fit_ratio", "detour_ratio",
        "connector_km", "anchors_total", "anchors_dropped", "has_climb", "climb_segments",
        "warnings", "center", "bounds",
    }
    assert set(d) == expected_keys
    seg = d["segments"][0]
    assert {"kind", "points", "km", "climb", "labels", "climb_notes"} <= set(seg)
    assert d["outline"] and len(d["outline"]) >= 3
    assert all(isinstance(p, list) and len(p) == 2 for p in d["outline"])


def test_fit_shape_by_name_matches_fit_shape():
    g = grid_graph(50, 50.0)
    by_name = fit_shape_by_name("heart", g, START)
    direct = fit_shape(build_shape("heart"), g, START, shape="heart")
    assert by_name == direct


def test_fit_config_custom_rotations():
    custom = FitConfig(rotations=4, scales=(1.0,), top_k=2)
    g = grid_graph(30, 60.0)
    fit = fit_shape(build_shape("circle"), g, START, radius_m=600.0, shape="circle", config=custom)
    assert fit.rotation_deg in {0.0, 90.0, 180.0, 270.0}
    assert fit.similarity >= 0.6  # 细网格上的圆同样贴合（严格公式）
