"""WGS-84 ↔ GCJ-02（火星坐标）转换：国测局公开偏移算法 + 迭代反算。

坐标系约定（M9）：引擎与存储一律 WGS-84；仅在展示到腾讯/高德等 GCJ-02 底图
前调用本模块转换。中国境外（含港澳台以外的公海等）坐标原样返回。

正算是国测局公开的确定性偏移公式（与开源 eviltransform 实现一致，已用其公开
测试数据对 (31.1774276, 121.5272106) → (31.17530398364597, 121.531541859215)
校验到 1e-6° 以内）；反算用不动点迭代（偏移量在单点邻域内变化极小，
数十次内收敛到 1e-9°），往返误差 < 1e-6°。纯函数、无 IO。
"""
from __future__ import annotations

import math

# 克拉索夫斯基椭球参数（国测局公开算法所用）
_A = 6378245.0
_EE = 0.00669342162296594323

# 中国粗略包围盒（经纬度），界外不做偏移
_CHINA_LAT_RANGE = (3.86, 53.55)
_CHINA_LON_RANGE = (73.66, 135.05)

_MAX_ITERATIONS = 30
_CONVERGE_DEG = 1e-9  # 迭代收敛阈值（度）


def out_of_china(lat: float, lon: float) -> bool:
    """坐标是否落在中国粗略包围盒之外（界外坐标不做 GCJ-02 偏移）。"""
    return not (
        _CHINA_LON_RANGE[0] < lon < _CHINA_LON_RANGE[1]
        and _CHINA_LAT_RANGE[0] < lat < _CHINA_LAT_RANGE[1]
    )


def _transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def _delta(lat: float, lon: float) -> tuple[float, float]:
    """WGS-84 → GCJ-02 的偏移量 (dlat, dlon)（度）。"""
    dlat = _transform_lat(lon - 105.0, lat - 35.0)
    dlon = _transform_lon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1.0 - _EE * magic * magic
    sqrt_magic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_A * (1.0 - _EE)) / (magic * sqrt_magic) * math.pi)
    dlon = (dlon * 180.0) / (_A / sqrt_magic * math.cos(radlat) * math.pi)
    return dlat, dlon


def wgs84_to_gcj02(lat: float, lon: float) -> tuple[float, float]:
    """WGS-84 → GCJ-02；境外原样返回。"""
    if out_of_china(lat, lon):
        return (lat, lon)
    dlat, dlon = _delta(lat, lon)
    return (lat + dlat, lon + dlon)


def gcj02_to_wgs84(lat: float, lon: float) -> tuple[float, float]:
    """GCJ-02 → WGS-84：不动点迭代反算，往返误差 < 1e-6°；境外原样返回。"""
    if out_of_china(lat, lon):
        return (lat, lon)
    wlat, wlon = lat, lon
    for _ in range(_MAX_ITERATIONS):
        dlat, dlon = _delta(wlat, wlon)
        next_wlat, next_wlon = lat - dlat, lon - dlon
        if abs(next_wlat - wlat) < _CONVERGE_DEG and abs(next_wlon - wlon) < _CONVERGE_DEG:
            wlat, wlon = next_wlat, next_wlon
            break
        wlat, wlon = next_wlat, next_wlon
    return (wlat, wlon)
