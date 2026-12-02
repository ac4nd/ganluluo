"""GCJ-02 火星坐标转换测试：公开算法标准参考对、往返精度、境外原样返回。"""
import pytest

from app.assistant.gcj02 import gcj02_to_wgs84, out_of_china, wgs84_to_gcj02

# eviltransform 公开测试数据：WGS-84 → GCJ-02 已知对应点（上海）
WGS_REF = (31.1774276, 121.5272106)
GCJ_REF = (31.17530398364597, 121.531541859215)


# ---------- wgs84_to_gcj02 ----------


def test_wgs84_to_gcj02_known_reference_pair():
    got = wgs84_to_gcj02(*WGS_REF)
    assert got == pytest.approx(GCJ_REF, abs=1e-6)


def test_wgs84_to_gcj02_offsets_are_small_and_directional():
    lat, lon = wgs84_to_gcj02(39.9087, 116.3975)  # 北京
    assert -0.01 < lat - 39.9087 < 0.01
    assert 0.0 < lon - 116.3975 < 0.01  # 境内偏移约几百米，经度向东南偏


# ---------- gcj02_to_wgs84 ----------


def test_gcj02_round_trip_inside_china_within_1e6():
    for lat, lon in [
        (39.9087, 116.3975),  # 北京
        (31.1774276, 121.5272106),  # 上海
        (23.1291, 113.2644),  # 广州
        (30.6586, 104.0648),  # 成都
        (43.8256, 87.6168),  # 乌鲁木齐（西北）
        (29.6604, 91.1322),  # 拉萨
        (18.2528, 109.5119),  # 三亚（南端）
        (53.0, 124.0),  # 漠河附近（北端）
    ]:
        gcj = wgs84_to_gcj02(lat, lon)
        back = gcj02_to_wgs84(*gcj)
        assert back == pytest.approx((lat, lon), abs=1e-6)


def test_gcj02_to_wgs84_forward_round_trip():
    # 反方向也闭合：gcj → wgs → gcj
    for gcj in [GCJ_REF, (39.91341024248344, 116.40214044351267)]:
        wgs = gcj02_to_wgs84(*gcj)
        assert wgs84_to_gcj02(*wgs) == pytest.approx(gcj, abs=1e-6)


def test_outside_china_unchanged_both_directions():
    for lat, lon in [(40.7128, -74.0060), (51.5074, -0.1278), (35.6762, 139.6503), (0.0, 0.0)]:
        assert wgs84_to_gcj02(lat, lon) == (lat, lon)
        assert gcj02_to_wgs84(lat, lon) == (lat, lon)


# ---------- out_of_china ----------


def test_out_of_china_predicate():
    assert out_of_china(40.7128, -74.0060)
    assert out_of_china(60.0, 30.0)
    assert not out_of_china(31.1774276, 121.5272106)
    assert not out_of_china(39.9087, 116.3975)
    assert not out_of_china(18.2528, 109.5119)
