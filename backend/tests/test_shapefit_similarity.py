"""形状相似度测试：重采样、点-折线距离、chamfer、尺度/平移/旋转无关打分。"""
import math

import pytest

from app.assistant.shapefit.similarity import (
    chamfer,
    point_to_polyline_dist,
    resample_closed,
    resample_open,
    shape_similarity,
    similarity_from_chamfer,
)
from app.assistant.shapes import build_shape, normalize_closed

LAT0, LON0 = 30.0, 120.0
M_PER_DEG = math.radians(1.0) * 6371008.8  # 与 graph.py 同一套等距圆柱常数


def to_geo(pts: list[tuple[float, float]], scale_m: float = 800.0) -> list[tuple[float, float]]:
    """单位空间点列 → 起点附近的 (lat, lon) 轨迹（与拟合引擎同款投影）。"""
    k_lon = M_PER_DEG * math.cos(math.radians(LAT0))
    return [(LAT0 + y * scale_m / M_PER_DEG, LON0 + x * scale_m / k_lon) for x, y in pts]


def _rot(pts: list[tuple[float, float]], deg: float) -> list[tuple[float, float]]:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [(x * c - y * s, x * s + y * c) for x, y in pts]


# ---------- resample_closed / resample_open ----------


def test_resample_closed_exact_positions_on_square():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]  # 周长 40
    out = resample_closed(square, 5.0)
    assert len(out) == 8
    assert out == [
        (0.0, 0.0), (5.0, 0.0), (10.0, 0.0), (10.0, 5.0),
        (10.0, 10.0), (5.0, 10.0), (0.0, 10.0), (0.0, 5.0),
    ]


def test_resample_closed_min_three_and_no_closing_duplicate():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    assert len(resample_closed(square, 100.0)) == 3  # 步长大于周长也至少 3 点
    closed = square + [square[0]]
    assert resample_closed(closed, 5.0) == resample_closed(square, 5.0)  # 闭合重复点可含可不含


def test_resample_open_includes_both_endpoints():
    out = resample_open([(0.0, 0.0), (10.0, 0.0)], 2.5)
    assert out == [(0.0, 0.0), (2.5, 0.0), (5.0, 0.0), (7.5, 0.0), (10.0, 0.0)]
    assert resample_open([(0.0, 0.0), (10.0, 0.0)], 3.0)[0] == (0.0, 0.0)  # 首点保留
    assert resample_open([(0.0, 0.0), (10.0, 0.0)], 3.0)[-1] == (10.0, 0.0)  # 末点保留


# ---------- point_to_polyline_dist ----------


def test_point_to_polyline_dist_open_segments():
    assert point_to_polyline_dist((5.0, 3.0), [(0.0, 0.0), (10.0, 0.0)], closed=False) == pytest.approx(3.0)
    assert point_to_polyline_dist((-2.0, 0.0), [(0.0, 0.0), (10.0, 0.0)], closed=False) == pytest.approx(2.0)
    # 端点处取最近端点
    assert point_to_polyline_dist((-3.0, 4.0), [(0.0, 0.0), (10.0, 0.0)], closed=False) == pytest.approx(5.0)


def test_point_to_polyline_dist_closed_includes_closing_segment():
    poly = [(0.0, 0.0), (5.0, 0.0), (5.0, 5.0)]
    # 闭合段 (5,5)→(0,0)（对角线）恰好穿过 (1.5, 1.5)
    assert point_to_polyline_dist((1.5, 1.5), poly, closed=True) == pytest.approx(0.0, abs=1e-9)
    # 开放折线不含闭合段：同一 最近的是底边，距离 1.5
    assert point_to_polyline_dist((1.5, 1.5), poly, closed=False) == pytest.approx(1.5)


# ---------- 相似度公式（fit 与 shape_similarity 共用） ----------


def test_similarity_from_chamfer_shared_formula():
    assert similarity_from_chamfer(0.0, 1.0) == 1.0
    assert similarity_from_chamfer(0.1, 1.0) == pytest.approx(0.6)  # 1 − 0.1/0.25
    assert similarity_from_chamfer(0.25, 1.0) == 0.0  # 恰好到 0
    assert similarity_from_chamfer(0.9, 1.0) == 0.0  # 下限截断
    assert similarity_from_chamfer(10.0, 100.0, 0.5) == pytest.approx(0.8)  # 自定义比例


# ---------- chamfer ----------


def test_chamfer_identical_is_zero():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    assert chamfer(square, square) == pytest.approx(0.0, abs=1e-9)


def test_chamfer_monotone_in_offset_and_symmetric():
    a = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    near = [(1.0, 0.0), (11.0, 0.0), (11.0, 10.0), (1.0, 10.0)]
    far = [(5.0, 0.0), (15.0, 0.0), (15.0, 10.0), (5.0, 10.0)]
    assert chamfer(a, near) > 0
    assert chamfer(a, near) < chamfer(a, far)  # 偏移越大越远
    assert chamfer(a, near) == chamfer(near, a)  # 对称
    # 顶点距离：两顶点落在 far 边上（0）、两顶点距 5 → 对称均值恰为 2.5
    assert chamfer(a, far) == pytest.approx(2.5, abs=1e-9)


# ---------- shape_similarity ----------


def test_shape_similarity_exact_heart_is_one():
    outline = build_shape("heart")
    track = to_geo(outline)
    sim = shape_similarity(track, outline)
    assert sim >= 0.99


def test_shape_similarity_scale_translation_rotation_invariant():
    outline = build_shape("heart")
    base = shape_similarity(to_geo(outline), outline)
    # 旋转 15°（恰为一个搜索步）、放大 1.7 倍、平移到另一地点
    moved = [(1.7 * x + 0.3, 1.7 * y + 0.2) for x, y in _rot(outline, 15.0)]
    sim_moved = shape_similarity(to_geo(moved, scale_m=1500.0), outline)
    assert base >= 0.99
    assert sim_moved >= 0.99
    # 非整步旋转（7°）仍在搜索粒度容差内高分
    sim_7 = shape_similarity(to_geo([(1.7 * x, 1.7 * y) for x, y in _rot(outline, 7.0)]), outline)
    assert sim_7 >= 0.8  # 新公式更严：7° 偏移的 chamfer ≈ 0.037 → ≈ 0.85


def test_shape_similarity_straight_line_is_low():
    outline = build_shape("heart")
    circle_sim = shape_similarity(to_geo(build_shape("circle")), outline)
    line_sim = shape_similarity(to_geo([(-1.0, 0.0), (1.0, 0.0)]), outline)
    assert line_sim < 0.2  # 严格公式下直线几乎不得分
    assert line_sim < circle_sim < 0.2  # 直线 < 圆（0.056）< 1


def test_shape_similarity_tolerates_small_jitter():
    outline = build_shape("heart")
    jitter = [(x + 0.01 * ((i % 5) - 2), y + 0.01 * ((i % 3) - 1)) for i, (x, y) in enumerate(outline)]
    assert shape_similarity(to_geo(jitter), outline) >= 0.85


def test_shape_similarity_deterministic():
    outline = build_shape("heart")
    track = to_geo(outline)
    assert shape_similarity(track, outline) == shape_similarity(track, outline)


def test_shape_similarity_degenerate_track_is_zero():
    # 退化轨迹（单点）无法构成形状：返回 0 而非抛错
    assert shape_similarity([(LAT0, LON0)], build_shape("heart")) == 0.0


def test_normalize_and_similarity_units_are_radius_units():
    # 归一化半径为 1，相似度 = 1 − chamfer / 0.25（严格公式）
    heart = normalize_closed(build_shape("heart"))[0]
    circle = normalize_closed(build_shape("circle"))[0]
    d = chamfer(heart, circle)
    assert 0.0 < d < 1.0
    assert shape_similarity(to_geo(build_shape("circle")), build_shape("heart")) == pytest.approx(
        1.0 - d / 0.25, abs=0.02)
    assert shape_similarity(to_geo(build_shape("circle")), build_shape("heart")) < 0.2
