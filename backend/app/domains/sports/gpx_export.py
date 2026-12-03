"""GPX 1.1 导出（纯函数）：WGS-84 轨迹点列 → GPX 文本 + 下载响应头。

形状路线（assistant/creative）与路线库轨迹（sports/routes）两个下载端点共用。
坐标一律 WGS-84（GPX 标准）——不得把 GCJ-02 展示坐标写进文件。
点清洗口径（clean_points，GPX/KML/KMZ 的解析与导出共用）：位置非法（非数值、
NaN/inf、越界）才丢点；海拔缺失或非法置空（不写 <ele>）。
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import gpxpy.gpx

GPX_MEDIA_TYPE = "application/gpx+xml"
CREATOR = "ganluluo"

Point = tuple[float, float, float | None]  # (lat, lon, ele_m)；ele 为 None 时不写 <ele>
Segment = Sequence[Point]

_ASCII_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_HEADER_UNSAFE = re.compile(r"[\x00-\x1f\x7f\"\\]")


def _as_finite(value: Any) -> float | None:
    """有限数值 → float；None、非数值、NaN/inf → None。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def segment_from_track_points(points: Iterable[Mapping[str, Any]] | None) -> list[Point]:
    """路线库 track_points JSON（[{lat, lon, ele?}]）→ 单段点列。

    位置畸形的点（缺字段/非数值/NaN）跳过；位置合法但海拔缺省、null 或非数值时
    保留该点并按无海拔（None）。经纬度范围校验交给 build_gpx。
    """
    out: list[Point] = []
    for p in points or []:
        try:
            raw_lat, raw_lon, raw_ele = p["lat"], p["lon"], p.get("ele")
        except (AttributeError, KeyError, TypeError):
            continue
        lat, lon = _as_finite(raw_lat), _as_finite(raw_lon)
        if lat is not None and lon is not None:
            out.append((lat, lon, _as_finite(raw_ele)))
    return out


def clean_points(points: Iterable[Sequence[Any]]) -> list[Point]:
    """点清洗（导入解析与三种格式的导出共用）：位置非法（非数值/NaN/inf/越界）丢点，海拔非法置空。"""
    out: list[Point] = []
    for raw in points:
        lat, lon = _as_finite(raw[0]), _as_finite(raw[1])
        if lat is None or lon is None or not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0:
            continue
        out.append((lat, lon, _as_finite(raw[2])))
    return out


def build_gpx(name: str, segments: Iterable[Segment], *, description: str = "",
              created_at: datetime | None = None) -> str:
    """轨迹点列 → GPX 1.1 文本（单个 <trk>，每段一个 <trkseg>）。

    点先过 clean_points；有效点不足 2 个的段整段丢弃；最终不足 2 个点 →
    ValueError("轨迹点不足")。
    """
    gpx = gpxpy.gpx.GPX()
    gpx.creator = CREATOR
    gpx.name = name
    gpx.description = description
    gpx.time = created_at or datetime.now(UTC)
    track = gpxpy.gpx.GPXTrack(name=name, description=description or None)
    gpx.tracks.append(track)
    written = 0
    for points in segments:
        pts = clean_points(points)
        if len(pts) < 2:
            continue
        seg = gpxpy.gpx.GPXTrackSegment()
        seg.points.extend(gpxpy.gpx.GPXTrackPoint(latitude=lat, longitude=lon, elevation=ele)
                          for lat, lon, ele in pts)
        track.segments.append(seg)
        written += len(pts)
    if written < 2:
        raise ValueError("轨迹点不足")
    return gpx.to_xml()


def attachment_headers(filename: str, ext: str = "gpx") -> dict[str, str]:
    """下载响应头：ASCII 兜底文件名 + RFC 5987 的 UTF-8 文件名（中文文件名靠后者）。

    文件名来自路线名（外部输入）：去掉控制字符与引号防头部注入，统一补 .{ext} 后缀；
    全非 ASCII 的名字 ASCII 兜底为 route.{ext}。
    """
    ext = ext.lower().lstrip(".")
    name = _HEADER_UNSAFE.sub("_", filename).strip() or "route"
    if not name.lower().endswith(f".{ext}"):
        name += f".{ext}"
    ascii_name = _ASCII_SAFE.sub("_", name.encode("ascii", "replace").decode("ascii"))
    if not ascii_name[: -len(ext) - 1].strip("._-"):
        ascii_name = f"route.{ext}"
    return {"Content-Disposition":
            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"}
