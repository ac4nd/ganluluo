"""轨迹文件格式（GPX / KML / KMZ）：导入解析与导出构建的分发（纯函数）。

导入（用户上传，track_service.parse_track_points 调用）：
- detect_track_format(data) 按内容探测：KMZ 魔数 PK\\x03\\x04 → kmz；<kml 根元素 → kml；
  其余 → gpx（文件后缀只做准入校验，解析以内容为准）；
- KML：按文档顺序收集 LineString / LinearRing（Polygon 只取外环）/ gx:Track 的坐标；
  Point（地标点）不是轨迹；
- 安全口径：解析前按文本拒绝 DOCTYPE / ENTITY 声明（没有 DTD 就没有实体可展开，外部
  实体也无从引入），并限制 KML 大小；KMZ 只读 .kml 成员且不落盘，成员数 / 单成员 /
  总解压量都有上限（zip bomb）。
导出（下载）：
- build_kml / build_kmz：KML 2.2（坐标 lon,lat[,ele]，经度在前）；KMZ = 仅含 doc.kml 的 zip；
- build_track_file(fmt, …) → (内容, 媒体类型)；TRACK_FORMATS 是三种格式的登记表。
坐标一律 WGS-84；点清洗口径同 GPX（gpx_export.clean_points：位置非法才丢点，海拔非法置空）。
"""
from __future__ import annotations

import codecs
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal
from xml.sax.saxutils import escape

from app.domains.sports.gpx_export import (
    GPX_MEDIA_TYPE,
    Point,
    Segment,
    build_gpx,
    clean_points,
)

TrackFormat = Literal["gpx", "kml", "kmz"]

KML_MEDIA_TYPE = "application/vnd.google-earth.kml+xml"
KMZ_MEDIA_TYPE = "application/vnd.google-earth.kmz"
KML_NS = "http://www.opengis.net/kml/2.2"

# 上限：单个 KML 字节（上传接口本身限 5MB）；KMZ 的成员数 / 单成员 / 总解压字节
# （压缩包上限 5MB，KML 压缩比约 5–10×）
_MAX_KML_BYTES = 16 * 1024 * 1024
_MAX_KMZ_MEMBERS = 50
_MAX_KMZ_MEMBER_BYTES = 32 * 1024 * 1024
_MAX_KMZ_TOTAL_BYTES = 64 * 1024 * 1024

_KMZ_MAGIC = b"PK\x03\x04"
# <kml / <KML / <gx:kml …：根元素名前允许一个命名空间前缀；只在文件开头一小段里找
_KML_ROOT_RE = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?[Kk][Mm][Ll](?=[\s/>])")
_XML_DECL_ENCODING_RE = re.compile(rb"^\s*<\?xml[^>]*?encoding\s*=\s*[\"']([A-Za-z0-9._-]+)[\"']")
# XML 1.0 不允许的控制字符（制表/换行/回车除外）
_XML_INVALID_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


# ---------- 导入：解码与格式探测 ----------


def decode_xml(data: bytes) -> str:
    """XML 字节 → 文本：BOM 优先，其次 XML 声明的编码，都没有按 UTF-8。

    中文工具导出的 KML 常声明 GB2312 却含 GBK 扩展字符，解不动时升级到 GB18030；
    编码未知或与内容不符 → ValueError（由接口映射为 422）。
    """
    if data.startswith(codecs.BOM_UTF8):
        return data.decode("utf-8-sig")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise ValueError("文件编码与内容不符（UTF-16）") from exc
    match = _XML_DECL_ENCODING_RE.match(data[:512])
    encoding = match.group(1).decode("ascii").lower() if match else "utf-8"
    try:
        return data.decode(encoding)
    except LookupError as exc:
        raise ValueError(f"无法识别的文件编码：{encoding}") from exc
    except UnicodeDecodeError as exc:
        if encoding.replace("-", "").replace("_", "") in {"gb2312", "gbk"}:
            try:
                return data.decode("gb18030")
            except UnicodeDecodeError:
                pass
        raise ValueError(f"文件编码与内容不符（{encoding}）") from exc


def detect_track_format(data: bytes) -> TrackFormat:
    """按内容探测轨迹格式（不信任文件后缀）。"""
    if data.startswith(_KMZ_MAGIC):
        return "kmz"
    if _KML_ROOT_RE.search(data[:65536]):
        return "kml"
    return "gpx"


def _local(tag: str) -> str:
    """去掉命名空间后的元素名（KML 2.0/2.1/2.2 与 gx: 前缀都能对上）。"""
    return tag.rsplit("}", 1)[-1]


def _to_point(lon: str, lat: str, ele: str) -> Point | None:
    """坐标分量 → 点：位置解析不出 → None；海拔缺失或非法按无海拔（位置仍有效就保留）。"""
    try:
        lat_f, lon_f = float(lat), float(lon)
    except ValueError:
        return None
    try:
        ele_f: float | None = float(ele) if ele.strip() else None
    except ValueError:
        ele_f = None
    return (lat_f, lon_f, ele_f)


def _parse_coordinates(text: str) -> list[Point]:
    """`lon,lat[,alt]` 以空白分隔的坐标串 → 点列（范围校验交给 clean_points）。"""
    out: list[Point] = []
    for token in text.split():
        parts = token.split(",")
        if len(parts) < 2:
            continue
        point = _to_point(parts[0], parts[1], parts[2] if len(parts) > 2 else "")
        if point is not None:
            out.append(point)
    return out


def _kml_root(data: bytes) -> ET.Element:
    """不可信 KML 的安全入口：限大小 → 解码 → 字面量拒绝 DOCTYPE / ENTITY → 才交给解析器。"""
    if len(data) > _MAX_KML_BYTES:
        raise ValueError("KML 文件过大")
    text = decode_xml(data).lstrip("\ufeff")
    upper = text.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ValueError("KML 含 DOCTYPE / ENTITY 声明，已拒绝")
    try:
        return ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"KML 解析失败：{exc}") from None


def parse_kml_points(data: bytes) -> list[Point]:
    """KML 字节 → (lat, lon, ele) 点列，按文档顺序；解析不了 / 含 DTD → ValueError。"""
    root = _kml_root(data)
    parent = {child: node for node in root.iter() for child in node}
    points: list[Point] = []
    for node in root.iter():
        name = _local(node.tag)
        if name == "coordinates":
            holder = parent.get(node)
            holder_name = _local(holder.tag) if holder is not None else ""
            if holder_name == "Point":
                continue  # 地标点（waypoint）不是轨迹
            if holder is not None and holder_name == "LinearRing":
                ring_holder = parent.get(holder)
                if ring_holder is not None and _local(ring_holder.tag) == "innerBoundaryIs":
                    continue  # 多边形的内环（洞）不是轨迹
            points.extend(clean_points(_parse_coordinates(node.text or "")))
        elif name == "coord":  # <gx:Track> / <gx:MultiTrack>：每个元素是 `lon lat [alt]`
            parts = (node.text or "").split()
            if len(parts) >= 2:
                point = _to_point(parts[0], parts[1], parts[2] if len(parts) > 2 else "")
                if point is not None:
                    points.extend(clean_points([point]))
    return points


def _is_kml_member(filename: str) -> bool:
    base = filename.rsplit("/", 1)[-1]
    return (base.lower().endswith(".kml") and not base.startswith(".")
            and not filename.startswith("__MACOSX/"))


def parse_kmz_points(data: bytes) -> list[Point]:
    """KMZ 字节 → 点列：在内存里读各个 .kml 成员（不落盘），按压缩包内的顺序拼接。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise ValueError("KMZ 不是有效的压缩包") from exc
    with archive:
        members = [info for info in archive.infolist()
                   if not info.is_dir() and _is_kml_member(info.filename)]
        if not members:
            raise ValueError("KMZ 内没有 .kml 文件")
        if len(members) > _MAX_KMZ_MEMBERS:
            raise ValueError("KMZ 内 .kml 文件过多")
        points: list[Point] = []
        total = 0
        for info in members:
            try:
                # 只读上限 + 1 字节：zip 头里声明的解压大小可伪造，按实际读取量卡
                with archive.open(info) as handle:
                    raw = handle.read(_MAX_KMZ_MEMBER_BYTES + 1)
            except RuntimeError as exc:
                raise ValueError("KMZ 内的 KML 已加密，无法读取") from exc
            except zipfile.BadZipFile as exc:
                raise ValueError("KMZ 数据损坏，无法读取") from exc
            total += len(raw)
            if len(raw) > _MAX_KMZ_MEMBER_BYTES or total > _MAX_KMZ_TOTAL_BYTES:
                raise ValueError("KMZ 解压后过大")
            points.extend(parse_kml_points(raw))
    return points


# ---------- 导出：KML / KMZ ----------


def _xml_text(value: str) -> str:
    return _XML_INVALID_RE.sub("", value)


def _fmt_ele(ele: float) -> str:
    # 定点小数去掉多余的 0：不用科学计数法（1e+03 这类写法 KML 工具不认）
    return f"{ele:.2f}".rstrip("0").rstrip(".")


def _fmt_coord(point: Point) -> str:
    lat, lon, ele = point
    base = f"{lon:.6f},{lat:.6f}"
    return base if ele is None else f"{base},{_fmt_ele(ele)}"


def build_kml(name: str, segments: Iterable[Segment], *, description: str = "") -> str:
    """轨迹点列 → KML 2.2 文本：一个 Placemark，1 段是 <LineString>，多段是
    <MultiGeometry> 里的多个 <LineString>（地图上是一条连续折线）。

    坐标 lon,lat[,ele]（KML 规定经度在前），tessellate=1 贴地；点先过 clean_points，
    有效点不足 2 个的段丢弃；最终不足 2 个点 → ValueError("轨迹点不足")。
    结构固定、只有名称与描述是自由文本（经 XML 转义），所以直接拼模板而不走
    ElementTree 序列化（它的 default_namespace 与 id 这类无前缀属性不兼容）。
    """
    lines = [pts for pts in (clean_points(points) for points in segments) if len(pts) >= 2]
    if sum(map(len, lines)) < 2:
        raise ValueError("轨迹点不足")
    title = escape(_xml_text(name))
    desc = escape(_xml_text(description))
    multi = len(lines) > 1
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<kml xmlns="{KML_NS}">',
        "<Document>",
        "<open>1</open>",
        f"<name>{title}</name>",
    ]
    if desc:
        parts.append(f"<description>{desc}</description>")
    parts += [
        # 品牌绿 #a4f150 的 KML 写法（aabbggrr）
        '<Style id="track"><LineStyle><color>ff50f1a4</color><width>3</width></LineStyle></Style>',
        "<Placemark>",
        f"<name>{title}</name>",
    ]
    if desc:
        parts.append(f"<description>{desc}</description>")
    parts.append("<styleUrl>#track</styleUrl>")
    if multi:
        parts.append("<MultiGeometry>")
    for pts in lines:
        coords = " ".join(map(_fmt_coord, pts))
        parts.append(f"<LineString><tessellate>1</tessellate><coordinates>{coords}</coordinates></LineString>")
    if multi:
        parts.append("</MultiGeometry>")
    parts += ["</Placemark>", "</Document>", "</kml>"]
    return "\n".join(parts)


def build_kmz(name: str, segments: Iterable[Segment], *, description: str = "") -> bytes:
    """轨迹点列 → KMZ 字节（仅含 doc.kml 的 zip）。点不足 2 个 → ValueError。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("doc.kml", build_kml(name, segments, description=description))
    return buffer.getvalue()


# ---------- 导出分发 ----------


@dataclass(frozen=True, slots=True)
class TrackFormatInfo:
    ext: str
    media_type: str
    build: Callable[..., str | bytes]


TRACK_FORMATS: dict[str, TrackFormatInfo] = {
    "gpx": TrackFormatInfo("gpx", GPX_MEDIA_TYPE, build_gpx),
    "kml": TrackFormatInfo("kml", KML_MEDIA_TYPE, build_kml),
    "kmz": TrackFormatInfo("kmz", KMZ_MEDIA_TYPE, build_kmz),
}


def build_track_file(fmt: str, name: str, segments: Iterable[Segment], *,
                     description: str = "") -> tuple[str | bytes, str]:
    """按格式构建轨迹文件 → (内容, 媒体类型)；未知格式 / 点不足 → ValueError。"""
    info = TRACK_FORMATS.get(fmt)
    if info is None:
        raise ValueError(f"不支持的轨迹格式：{fmt}")
    return info.build(name, segments, description=description), info.media_type
