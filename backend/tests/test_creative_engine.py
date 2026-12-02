"""创意轨迹拼接引擎纯函数测试：形状库性质、相似变换精度、段匹配与端到端拼接。"""
import itertools
import math

import pytest

from app.assistant.creative import (
    TrackPts,
    _haversine_km,
    _match_edge,
    _transform,
    build_creative_route,
)
from app.assistant.shapes import SHAPE_KEYWORDS, build_shape, detect_shape, shape_edges

ORIGIN = (31.0, 119.0)
SCALE_KM = 8.0


# ---------- detect_shape / SHAPE_KEYWORDS ----------


def test_shape_keywords_mapping_complete():
    assert SHAPE_KEYWORDS["爱心"] == "heart"
    assert SHAPE_KEYWORDS["心形"] == "heart"
    assert SHAPE_KEYWORDS["heart"] == "heart"
    assert SHAPE_KEYWORDS["圆形"] == "circle"
    assert SHAPE_KEYWORDS["环形"] == "circle"
    assert SHAPE_KEYWORDS["圆圈"] == "circle"
    assert SHAPE_KEYWORDS["八字"] == "eight"
    assert SHAPE_KEYWORDS["8字"] == "eight"
    assert SHAPE_KEYWORDS["8 字"] == "eight"
    assert SHAPE_KEYWORDS["五角星"] == "star"
    assert SHAPE_KEYWORDS["星星"] == "star"
    assert SHAPE_KEYWORDS["矩形"] == "rect"
    assert SHAPE_KEYWORDS["方形"] == "rect"


def test_detect_shape_hits_and_misses():
    assert detect_shape("走一条爱心轨迹") == "heart"
    assert detect_shape("我想跑个8字") == "eight"
    assert detect_shape("来个 8 字路线") == "eight"
    assert detect_shape("画个五角星") == "star"
    assert detect_shape("方形路线") == "rect"
    assert detect_shape("heart shape please") == "heart"
    assert detect_shape("随便走走") is None
    assert detect_shape("") is None


# ---------- build_shape ----------


def test_build_shape_heart_properties():
    pts = build_shape("heart")
    assert len(pts) == 24 + 1  # 24 采样点 + 闭合端点
    assert pts[0] == pts[-1]  # 闭合：首尾相同
    for x, y in pts:
        assert -1.2 <= x <= 1.2 and -1.2 <= y <= 1.2  # 归一化到约 [-1,1]


def test_build_shape_circle_closed_unit():
    pts = build_shape("circle")
    assert len(pts) == 25 and pts[0] == pts[-1]
    for x, y in pts:
        assert abs(math.hypot(x, y) - 1.0) < 1e-9  # 正 N 边形逼近单位圆


def test_build_shape_eight_lemniscate():
    pts = build_shape("eight", points_per_shape=24)
    assert len(pts) == 25 and pts[0] == pts[-1] == (0.0, 0.0)  # t=0 与 t=2π 同点闭合
    for x, y in pts:
        assert -1.0 <= x <= 1.0 and -1.0 <= y <= 1.0  # sin/sin2 值域


def test_build_shape_star_fixed_vertices():
    pts = build_shape("star")
    assert len(pts) == 11  # 5 角 10 顶点 + 闭合
    assert pts[0] == pts[-1]
    norms = [math.hypot(x, y) for x, y in pts[:-1]]
    for n in norms:  # 顶点只会落在外半径 1 / 内半径 0.45
        assert abs(n - 1.0) < 1e-9 or abs(n - 0.45) < 1e-9
    assert any(abs(n - 1.0) < 1e-9 for n in norms)
    assert any(abs(n - 0.45) < 1e-9 for n in norms)


def test_build_shape_rect_corners_closed():
    pts = build_shape("rect")
    assert len(pts) == 5 and pts[0] == pts[-1]
    for x, y in pts[:-1]:
        assert (x, y) in {(-0.7, -0.5), (0.7, -0.5), (0.7, 0.5), (-0.7, 0.5)}


def test_build_shape_unknown_raises():
    with pytest.raises(ValueError, match="未知形状"):
        build_shape("triangle")


# ---------- shape_edges ----------


def test_shape_edges_count_chaining_and_closure():
    pts = build_shape("heart")  # 25 点（含闭合端点）
    edges = shape_edges(pts)
    assert len(edges) == 24  # 末边闭合回起点
    for a, b, length in edges:
        assert length == pytest.approx(math.dist(a, b))
        assert length > 0
    for i in range(len(edges) - 1):
        assert edges[i][1] == edges[i + 1][0]  # 逐边衔接
    assert edges[-1][1] == pts[0]  # 最后一条边闭合回起点


def test_shape_edges_rect_lengths():
    edges = shape_edges(build_shape("rect"))
    lengths = [e[2] for e in edges]
    assert lengths == pytest.approx([1.4, 1.0, 1.4, 1.0])


# ---------- _haversine_km / _transform ----------


def test_haversine_km_known_distance():
    # 北京天安门 -> 上海人民广场 约 1067km
    a = {"lat": 39.9087, "lon": 116.3975}
    b = {"lat": 31.2304, "lon": 121.4737}
    assert 1050.0 < _haversine_km(a, b) < 1090.0
    assert _haversine_km(a, a) == 0.0


def test_transform_rotate_scale_translate():
    # 单位向量 (1,0) 变换到 dst_a=(2,3)→dst_b=(2,8)：旋转 90°、放大 5 倍
    out = _transform([(0.0, 0.0), (1.0, 0.0)], (2.0, 3.0), (2.0, 8.0))
    assert out[0] == (2.0, 3.0)  # src[0] → dst_a 精确
    assert abs(out[1][0] - 2.0) < 1e-9 and abs(out[1][1] - 8.0) < 1e-9  # src[-1] → dst_b


def test_transform_midpoint_and_identity_translation():
    out = _transform([(0.0, 0.0), (0.5, 0.0), (1.0, 0.0)], (2.0, 3.0), (2.0, 8.0))
    assert abs(out[1][0] - 2.0) < 1e-9 and abs(out[1][1] - 5.5) < 1e-9  # 中点旋转放大

    # src 位移零向量防护：退化为纯平移，全部点随 src[0] 移到 dst_a
    flat = _transform([(1.0, 1.0), (1.0, 1.0)], (5.0, 5.0), (9.0, 9.0))
    assert flat == [(5.0, 5.0), (5.0, 5.0)]


# ---------- 测试轨迹池构造 ----------


def _fine_heart_geo() -> list[dict[str, float]]:
    """heart 单位点列按边中点细分（48 段 ≈ 24 边 × 2），映射到 origin 附近地理坐标。

    与引擎同款映射：lat += y·scale/111、lon += x·scale/(111·cos(lat0))。
    """
    unit = build_shape("heart")
    fine: list[tuple[float, float]] = []
    for a, b in itertools.pairwise(unit):
        fine.append(a)
        fine.append(((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0))
    fine.append(unit[-1])
    lat0, lon0 = ORIGIN
    lon_k = 1.0 / (111.0 * math.cos(math.radians(lat0)))
    return [
        {"lat": lat0 + y * SCALE_KM / 111.0, "lon": lon0 + x * SCALE_KM * lon_k}
        for x, y in fine
    ]


def _heart_pool() -> list[TrackPts]:
    """3 条轨迹覆盖 heart 全部 24 边：每条 17 点（16 位移 = 8 条边 × 2 细分）。"""
    g = _fine_heart_geo()
    return [
        TrackPts(route_id=1, route_name="段A", points=g[0:17]),
        TrackPts(route_id=2, route_name="段B", points=g[16:33]),
        TrackPts(route_id=3, route_name="段C", points=g[32:49]),
    ]


# ---------- _match_edge ----------


def test_match_edge_hits_and_skips_used():
    tr = TrackPts(
        route_id=1,
        route_name="东西向轨迹",
        points=[
            {"lat": 31.0, "lon": 119.0},
            {"lat": 31.0, "lon": 119.01},
            {"lat": 31.0, "lon": 119.02},
            {"lat": 31.0, "lon": 119.03},
        ],
    )
    edge_a = (119.0, 31.0)  # (lon, lat) 平面
    edge_b = (119.021, 31.0)
    seg = _match_edge(edge_a, edge_b, [tr], set())
    assert seg is not None
    assert seg.kind == "real" and seg.route_id == 1 and seg.route_name == "东西向轨迹"
    assert abs(seg.points[0]["lat"] - 31.0) < 1e-9
    assert abs(seg.points[-1]["lon"] - 119.021) < 1e-9  # 端点对齐边终点
    assert seg.km > 0
    assert _match_edge(edge_a, edge_b, [tr], {1}) is None  # used_route_ids 跳过
    assert _match_edge(edge_a, edge_b, [], set()) is None  # 空池无候选


# ---------- build_creative_route 端到端 ----------


def test_build_creative_route_all_edges_real():
    route = build_creative_route("heart", _heart_pool(), origin=ORIGIN, scale_km=SCALE_KM)
    assert route.shape == "heart"
    assert len(route.segments) == 24  # heart 24 边 → 24 段
    assert all(s.kind == "real" for s in route.segments)
    assert all(s.route_id is not None and s.route_name for s in route.segments)
    assert all(len(s.points) >= 2 and s.km > 0 for s in route.segments)

    # 相邻段衔接：段 i 末点 == 段 i+1 首点（<1e-6）
    for cur, nxt in zip(route.segments, route.segments[1:]):
        assert abs(cur.points[-1]["lat"] - nxt.points[0]["lat"]) < 1e-6
        assert abs(cur.points[-1]["lon"] - nxt.points[0]["lon"]) < 1e-6

    # 总里程 ≈ scale_km × heart 单位周长（宽松 0.5-2 倍区间）
    unit = build_shape("heart")
    perimeter = sum(math.dist(a, b) for a, b in itertools.pairwise(unit))
    expected_km = perimeter * SCALE_KM
    assert 0.5 * expected_km <= route.total_km <= 2.0 * expected_km

    assert 0.0 <= route.coverage <= 1.0
    assert route.coverage == 1.0  # 全真实段

    # 起点落在 origin 附近（形状映射到 origin 为中心）
    assert abs(route.segments[0].points[0]["lat"] - ORIGIN[0]) < 0.2
    assert abs(route.segments[0].points[0]["lon"] - ORIGIN[1]) < 0.2


def test_build_creative_route_empty_pool_all_synthetic():
    route = build_creative_route("star", [], origin=ORIGIN, scale_km=SCALE_KM)
    assert route.shape == "star"
    assert len(route.segments) == 10  # star 11 点（含闭合）→ 10 边
    assert all(s.kind == "synthetic" for s in route.segments)
    assert all(s.route_id is None and s.route_name is None for s in route.segments)
    assert all(len(s.points) == 8 for s in route.segments)  # 8 点线性插值
    assert route.total_km > 0
    assert route.coverage == 0.0  # 无真实段
    for cur, nxt in zip(route.segments, route.segments[1:]):
        assert cur.points[-1] == pytest.approx(nxt.points[0])


def test_build_creative_route_mixed_pool_labels_honestly():
    g = _fine_heart_geo()
    pool = [TrackPts(route_id=7, route_name="部分段", points=g[0:17])]  # 只覆盖前 8 边方向
    route = build_creative_route("heart", pool, origin=ORIGIN, scale_km=SCALE_KM)
    kinds = {s.kind for s in route.segments}
    assert kinds == {"real", "synthetic"}  # 混合：部分真实 + 部分合成
    for s in route.segments:
        if s.kind == "real":
            assert s.route_id == 7 and s.route_name == "部分段"
        else:
            assert s.route_id is None and s.route_name is None  # 合成段诚实标注
    assert 0.0 < route.coverage < 1.0


def test_build_creative_route_deterministic():
    pool = _heart_pool()
    r1 = build_creative_route("heart", pool, origin=ORIGIN, scale_km=SCALE_KM)
    r2 = build_creative_route("heart", pool, origin=ORIGIN, scale_km=SCALE_KM)
    assert r1 == r2  # 同输入逐字节同输出（dataclass 逐字段相等）


def test_build_creative_route_unknown_shape_raises():
    with pytest.raises(ValueError, match="未知形状"):
        build_creative_route("triangle", [])
