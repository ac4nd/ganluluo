"""形状库测试：名称严格识别、闭合折线 DP 简化、弧长归一化、心形朝向订正。"""
import math

import pytest

from app.assistant.shapes import (
    SHAPE_KEYWORDS,
    SHAPE_LABELS,
    SHAPE_NAME_PATTERNS,
    build_shape,
    densify_closed,
    detect_shape,
    detect_shape_in_name,
    normalize_closed,
    simplify_closed,
)

# [(0,0)→(2,0)→(2,2)→(0,2) 方形，每条边中点向外鼓出 0.4（非共线，DP 小容差下应保留）]
_SQUARE_DENSE = [
    (0.0, 0.0), (1.0, 0.4), (2.0, 0.0), (2.4, 1.0), (2.0, 2.0), (1.0, 1.6), (0.0, 2.0), (-0.4, 1.0),
]
_SQUARE_DENSE_CLOSED = _SQUARE_DENSE + [_SQUARE_DENSE[0]]
_SQUARE_CORNERS = [(0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0)]


# ---------- 名称严格识别 ----------


def test_shape_labels_cover_all_shapes():
    assert SHAPE_LABELS == {
        "heart": "爱心", "circle": "圆形", "eight": "八字", "star": "五角星", "rect": "矩形",
    }


def test_shape_name_patterns_are_strict():
    # 严格模式：裸“环”/“圈”/“方”等宽泛词不作为独立分支（避免误命中普通路线名）
    for pattern in SHAPE_NAME_PATTERNS.values():
        for loose in ("环", "圈", "方", "圆"):
            branches = pattern.split("|")
            assert loose not in branches  # 不存在只含单个宽泛字的分支


def test_detect_shape_in_name_hits():
    assert detect_shape_in_name("爱心轨迹") == "heart"
    assert detect_shape_in_name("心形路线") == "heart"
    assert detect_shape_in_name("❤挑战赛") == "heart"
    assert detect_shape_in_name("heart shape loop") == "heart"
    assert detect_shape_in_name("圆圈跑道") == "circle"
    assert detect_shape_in_name("绕圆形广场") == "circle"
    assert detect_shape_in_name("8字夜跑") == "eight"
    assert detect_shape_in_name("8 字骑行") == "eight"
    assert detect_shape_in_name("五角星公园") == "star"
    assert detect_shape_in_name("矩形操场环线") == "rect"


def test_detect_shape_in_name_strict_misses():
    # 真实库内路线名：形容性质状词不得命中（避免“环形栈道”被当成圆形路线）
    assert detect_shape_in_name("环形栈道") is None
    assert detect_shape_in_name("方形围屋") is None
    assert detect_shape_in_name("跑圈路线") is None
    assert detect_shape_in_name("滨湖栈道") is None
    assert detect_shape_in_name("夜跑10公里") is None
    assert detect_shape_in_name("") is None


def test_detect_shape_in_name_first_pattern_wins():
    # 按固定顺序（heart 在前）命中第一个
    assert detect_shape_in_name("爱心与五角星") == "heart"


def test_detect_shape_chat_keywords_kept():
    # 聊天意图关键词（Task 4 clarify 使用）保持原行为
    assert SHAPE_KEYWORDS["爱心"] == "heart"
    assert SHAPE_KEYWORDS["环形"] == "circle"
    assert detect_shape("走一条爱心轨迹") == "heart"
    assert detect_shape("随便走走") is None


# ---------- build_shape：心形朝向订正 ----------


def test_build_shape_heart_tip_points_negative_y():
    pts = build_shape("heart")
    assert len(pts) == 25 and pts[0] == pts[-1]
    # 参数方程 t=0：顶部凹口 (0, 5/17)；t=π：尖端 (0, -1)——尖朝 -y，不做 y 翻转
    assert pts[0] == (0.0, 5.0 / 17.0)
    assert pts[12] == pytest.approx((0.0, -1.0), abs=1e-9)
    for x, y in pts:
        assert -1.0 <= x <= 1.0 and -1.0 <= y <= 1.0


def test_build_shape_all_shapes_closed_and_bounded():
    for name in ("heart", "circle", "eight", "star", "rect"):
        pts = build_shape(name)
        assert len(pts) >= 5
        assert pts[0] == pts[-1]  # 闭合：首尾相同
    assert build_shape("circle", points_per_shape=12)[0] == pytest.approx((1.0, 0.0), abs=1e-9)


def test_build_shape_unknown_raises():
    with pytest.raises(ValueError, match="未知形状"):
        build_shape("triangle")


# ---------- simplify_closed：闭合折线 DP ----------


def test_simplify_closed_keeps_corners_and_first_point():
    out = simplify_closed(_SQUARE_DENSE_CLOSED, 1.1)
    assert out == _SQUARE_CORNERS  # 中点被舍去、四个角保留、保首点
    assert out[-1] != out[0]  # 输出不含闭合重复点


def test_simplify_closed_with_or_without_closing_duplicate_same_result():
    assert simplify_closed(_SQUARE_DENSE_CLOSED, 1.1) == simplify_closed(_SQUARE_DENSE, 1.1)


def test_simplify_closed_small_tol_keeps_dense_points():
    out = simplify_closed(_SQUARE_DENSE_CLOSED, 0.1)
    assert out == _SQUARE_DENSE  # 容差小于中点到对角弦的距离：全部保留


def test_simplify_closed_output_at_least_three_points():
    # 共线往返闭合折线：DP 不能塌缩到 2 点
    out = simplify_closed([(0.0, 0.0), (1.0, 0.0), (2.0, 0.0), (1.0, 0.0), (0.0, 0.0)], 10.0)
    assert len(out) == 3
    assert out[0] == (0.0, 0.0)
    assert math.dist(out[0], out[2]) == pytest.approx(2.0)


def test_simplify_closed_deterministic():
    assert simplify_closed(_SQUARE_DENSE_CLOSED, 0.5) == simplify_closed(_SQUARE_DENSE_CLOSED, 0.5)


def test_simplify_closed_rejects_bad_input():
    with pytest.raises(ValueError):
        simplify_closed([(0.0, 0.0), (1.0, 1.0)], 0.1)
    with pytest.raises(ValueError):
        simplify_closed(_SQUARE_DENSE, -0.1)
    with pytest.raises(ValueError):
        # 去掉闭合重复点后只剩 2 个不同顶点的退化输入
        simplify_closed([(0.0, 0.0), (1.0, 1.0), (0.0, 0.0)], 0.1)


# ---------- normalize_closed：弧长归一化 ----------


def test_normalize_closed_unit_circle():
    circle = build_shape("circle", points_per_shape=24)  # 25 点含闭合
    norm, centroid, scale = normalize_closed(circle)
    assert len(norm) == 256
    assert norm[-1] != norm[0]  # 无闭合重复点
    assert centroid == pytest.approx((0.0, 0.0), abs=1e-6)
    assert scale == pytest.approx(1.0, abs=1e-6)
    radii = [math.hypot(x, y) for x, y in norm]
    assert max(radii) == pytest.approx(1.0, abs=1e-9)  # 最大半径归一


def test_normalize_closed_translation_and_scale_invariant():
    circle = build_shape("circle", points_per_shape=24)
    moved = [(50.0 + 100.0 * x, 30.0 + 100.0 * y) for x, y in circle]
    norm, centroid, scale = normalize_closed(moved)
    base, _, _ = normalize_closed(circle)
    assert centroid == pytest.approx((50.0, 30.0), abs=1e-3)
    assert scale == pytest.approx(100.0, abs=1e-3)
    for (x1, y1), (x2, y2) in zip(norm, base):
        assert (x1, y1) == pytest.approx((x2, y2), abs=1e-3)  # 平移缩放后归一形状不变


def test_normalize_closed_uniform_arc_length_sampling():
    circle = build_shape("circle", points_per_shape=360)
    norm, _, _ = normalize_closed(circle)
    steps = [math.dist(a, b) for a, b in zip(norm, norm[1:] + [norm[0]])]
    assert sum(steps) == pytest.approx(2 * math.pi, rel=1e-4)  # 内接多边形周长 ≈ 2π
    for step in steps:
        # 等弧长间距；样本直线距离跨过多边形顶点时有 ~1e-5 相对偏差，取 1e-4 容差
        assert step == pytest.approx(sum(steps) / 256, rel=1e-4)


def test_normalize_closed_heart_max_radius_one():
    norm, _centroid, scale = normalize_closed(build_shape("heart"))
    assert len(norm) == 256
    assert scale > 0
    assert max(math.hypot(x, y) for x, y in norm) == pytest.approx(1.0, abs=1e-9)
    # 心形上下对称：尖端恰好位于半周长处，必被弧长采样命中且是最远点
    assert min(y for _, y in norm) == pytest.approx(-1.0, abs=1e-9)


def test_normalize_closed_zero_scale_raises():
    with pytest.raises(ValueError):
        normalize_closed([(1.0, 1.0), (1.0, 1.0), (1.0, 1.0)])
    with pytest.raises(ValueError):
        normalize_closed([])


# ---------- densify_closed：长弦均匀加密 ----------


def test_densify_closed_splits_long_chords_evenly():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    out = densify_closed(square, 4.0)
    assert out[0] == (0.0, 0.0)  # 保首点
    assert len(out) == 12  # 每条 10 m 边分成 3 段（间距 10/3 ≤ 4）
    for a, b in zip(out, out[1:] + [out[0]]):  # 闭合逐段检查
        assert math.dist(a, b) <= 4.0 + 1e-9
    assert out[1] == pytest.approx((10.0 / 3.0, 0.0))  # 均匀插值
    assert out[-1] == pytest.approx((0.0, 10.0 / 3.0))  # 末条边是闭合边 (0,10)→(0,0) 的插值（无闭合重复点）


def test_densify_closed_unchanged_when_already_dense():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    assert densify_closed(square, 10.0) == square  # 间距恰等于上限：不变
    assert densify_closed(square, 100.0) == square


def test_densify_closed_handles_closing_duplicate_and_single_points():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    assert densify_closed(square + [square[0]], 4.0) == densify_closed(square, 4.0)
    assert densify_closed([(1.0, 2.0)], 5.0) == [(1.0, 2.0)]
    assert densify_closed([], 5.0) == []


def test_densify_closed_rejects_non_positive_spacing():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    with pytest.raises(ValueError):
        densify_closed(square, 0.0)
    with pytest.raises(ValueError):
        densify_closed(square, -1.0)
