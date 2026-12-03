"""GPX 导出：build_gpx 纯函数、下载响应头、形状路线行走顺序重排与导出文本。"""
import itertools
from datetime import UTC, datetime

import gpxpy
import pytest

from app.assistant import creative_service
from app.domains.sports.gpx_export import (
    GPX_MEDIA_TYPE,
    attachment_headers,
    build_gpx,
    segment_from_track_points,
)

CREATED = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


# ---------- build_gpx ----------


def test_build_gpx_round_trips_through_gpxpy():
    xml = build_gpx("爱心路线", [[(22.5, 114.05, 10.0), (22.5001, 114.0501, None)]],
                    description="相似度 77%", created_at=CREATED)
    gpx = gpxpy.parse(xml)
    assert gpx.creator == "ganluluo" and gpx.name == "爱心路线"
    assert len(gpx.tracks) == 1 and gpx.tracks[0].name == "爱心路线"
    pts = gpx.tracks[0].segments[0].points
    assert [(p.latitude, p.longitude) for p in pts] == [(22.5, 114.05), (22.5001, 114.0501)]
    assert pts[0].elevation == 10.0 and pts[1].elevation is None  # 无海拔不写 <ele>
    assert gpx.time == CREATED


def test_build_gpx_multiple_segments_and_invalid_points():
    xml = build_gpx("t", [
        [(0.0, 0.0, None), (0.001, 0.0, 5.0)],
        [(0.001, 0.0, None), (91.0, 0.0, None), (0.002, 0.0, None)],  # 越界纬度点被跳过
        [(5.0, 5.0, None)],  # 有效点不足 2 个：整段丢弃
    ], created_at=CREATED)
    segs = gpxpy.parse(xml).tracks[0].segments
    assert [len(s.points) for s in segs] == [2, 2]
    assert segs[1].points[1].latitude == 0.002


def test_build_gpx_escapes_text_and_requires_points():
    name = 'a<b & "c">'
    xml = build_gpx(name, [[(0.0, 0.0, None), (0.001, 0.0, None)]], description="x & y",
                    created_at=CREATED)
    assert gpxpy.parse(xml).tracks[0].name == name  # XML 转义后可原样解析回来
    with pytest.raises(ValueError):
        build_gpx("t", [], created_at=CREATED)
    with pytest.raises(ValueError):
        build_gpx("t", [[(95.0, 0.0, None), (0.0, 0.0, None)]], created_at=CREATED)  # 仅 1 个有效点


def test_build_gpx_skips_bad_positions_and_blanks_bad_elevation():
    """NaN/inf 坐标不得写进文件（lat="nan" 是非法 GPX）；海拔非法只置空、不丢点。"""
    nan, inf = float("nan"), float("inf")
    xml = build_gpx("t", [[(nan, 0.0, None), (0.0, inf, None), (0.0, 0.0, nan),
                           (0.001, 0.0, inf), (0.002, 0.0, 4.0)]], created_at=CREATED)
    pts = gpxpy.parse(xml).tracks[0].segments[0].points
    assert [(p.latitude, p.longitude, p.elevation) for p in pts] == [
        (0.0, 0.0, None), (0.001, 0.0, None), (0.002, 0.0, 4.0)]


# ---------- attachment_headers ----------


def test_attachment_headers_ascii_fallback_and_utf8_name():
    disp = attachment_headers('爱心"路线"\r\n.gpx')["Content-Disposition"]
    assert "\r" not in disp and "\n" not in disp  # 无头部注入
    assert disp.startswith("attachment; ") and "filename*=UTF-8''" in disp
    ascii_name = disp.split('filename="')[1].split('"')[0]
    assert ascii_name.isascii() and ascii_name.endswith(".gpx") and ascii_name == "route.gpx"
    plain = attachment_headers("trail one.gpx")["Content-Disposition"]
    assert 'filename="trail_one.gpx"' in plain and "filename*=UTF-8''trail%20one.gpx" in plain
    assert attachment_headers("noext")["Content-Disposition"].count(".gpx") == 2  # 自动补后缀
    assert GPX_MEDIA_TYPE == "application/gpx+xml"


# ---------- 路线库 track_points ----------


def test_segment_from_track_points_skips_malformed_and_normalizes_ele():
    """track_points JSON → 单段点列：位置畸形（缺字段/非数值/NaN）跳过，海拔缺省/非法置空。"""
    nan = float("nan")
    pts = segment_from_track_points([
        {"lat": 30.12, "lon": 118.82, "ele": 420},
        {"lat": "30.125", "lon": "118.825", "ele": None},  # 字符串数值、无海拔
        {"lat": 30.13, "lon": 118.83},  # ele 缺省
        {"lat": 30.135, "lon": 118.835, "ele": "n/a"},  # 非法海拔
        {"lat": 30.14, "lon": 118.84, "ele": nan},  # NaN 海拔
        {"lat": "x", "lon": 1.0}, {"lat": nan, "lon": 1.0}, {"lon": 1.0}, None, "junk",
    ])
    assert pts == [(30.12, 118.82, 420.0), (30.125, 118.825, None),
                   (30.13, 118.83, None), (30.135, 118.835, None), (30.14, 118.84, None)]
    assert segment_from_track_points(None) == []


# ---------- 形状路线：行走顺序 ----------


def _pts(pairs):
    return [(p[0], p[1], None) for p in pairs]


def test_walking_segments_reorders_access_around_loop():
    """展示时接驳段（去程+回程合写）排在环线之前；导出必须还原成
    起点 → 入口 → 环线（闭合于入口）→ 原路返回起点的真实步行顺序。"""
    result = {"segments": [
        {"kind": "access", "points": [[1.0, 1.0], [1.001, 1.0], [1.002, 1.0], [1.001, 1.0], [1.0, 1.0]]},
        {"kind": "road", "points": [[1.002, 1.0], [1.002, 1.002]]},
        {"kind": "connector", "points": [[1.002, 1.002], [1.0, 1.002]]},
        {"kind": "road", "points": [[1.0, 1.002], [1.002, 1.0]]},
    ]}
    segs = creative_service.walking_segments(result)
    assert segs == [
        _pts([[1.0, 1.0], [1.001, 1.0], [1.002, 1.0]]),
        _pts([[1.002, 1.0], [1.002, 1.002]]),
        _pts([[1.002, 1.002], [1.0, 1.002]]),
        _pts([[1.0, 1.002], [1.002, 1.0]]),
        _pts([[1.002, 1.0], [1.001, 1.0], [1.0, 1.0]]),
    ]
    assert all(a[-1][:2] == b[0][:2] for a, b in itertools.pairwise(segs))  # 行走连续：段首 == 上段尾


def test_walking_segments_connector_access_and_no_access():
    # 接驳是两点直线（展示无回程）：导出补上返回起点的一段
    segs = creative_service.walking_segments({"segments": [
        {"kind": "access", "points": [[1.0, 1.0], [1.002, 1.0]]},
        {"kind": "road", "points": [[1.002, 1.0], [1.0, 1.002], [1.002, 1.0]]},
    ]})
    assert [len(s) for s in segs] == [2, 3, 2]
    assert segs[0][0][:2] == (1.0, 1.0) and segs[-1][-1][:2] == (1.0, 1.0)
    # 无接驳：环线本身从起点开始，原样输出
    segs = creative_service.walking_segments({"segments": [
        {"kind": "road", "points": [[1.0, 1.0], [1.0, 1.002], [1.0, 1.0]]}]})
    assert segs == [_pts([[1.0, 1.0], [1.0, 1.002], [1.0, 1.0]])]
    assert creative_service.walking_segments({"segments": []}) == []


def test_export_gpx_uses_wgs84_result_and_describes_route():
    result = {
        "shape": "heart", "similarity": 0.7717, "fit_ratio": 1.0, "loop_km": 8.265,
        "total_km": 9.2126, "connector_km": 0.3, "has_climb": True,
        "warnings": ["4 个轮廓点附近没有可通行道路"],
        "segments": [
            {"kind": "access", "points": [[30.0, 120.0], [30.001, 120.0]]},
            {"kind": "road", "points": [[30.001, 120.0], [30.001, 120.001], [30.001, 120.0]]},
        ],
    }
    row = creative_service.CreativeRoute(id=1, user_id=1, shape="heart", origin_lat=30.0, origin_lon=120.0,
                                         radius_m=600.0, similarity=0.77, loop_km=8.3, access_km=0.1,
                                         total_km=8.4, connector_km=0.3, has_climb=True,
                                         warnings=[], result=result)
    xml, filename = creative_service.export_track(row)
    assert filename == "爱心路线.gpx"
    gpx = gpxpy.parse(xml)
    track = gpx.tracks[0]
    assert track.name == "爱心路线"
    assert "相似度 77%" in track.description and "贴合率 100%" in track.description
    assert "直线连接段，不可直接通行" in track.description and "攀爬" in track.description
    assert "没有可通行道路" in track.description
    # 坐标是落库的 WGS-84 原值（未经 GCJ-02 偏移），且行走顺序连续
    assert [(p.latitude, p.longitude) for p in track.segments[0].points] == [(30.0, 120.0), (30.001, 120.0)]
    assert track.segments[-1].points[-1].latitude == 30.0
