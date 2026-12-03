"""轨迹文件格式（GPX / KML / KMZ）：探测、KML/KMZ 解析、KML/KMZ 构建与导出分发。"""
import io
import xml.etree.ElementTree as ET
import zipfile

import gpxpy
import pytest

from app.domains.sports import track_format
from app.domains.sports.gpx_export import attachment_headers
from app.domains.sports.track_format import (
    KML_MEDIA_TYPE,
    KMZ_MEDIA_TYPE,
    TRACK_FORMATS,
    build_kml,
    build_kmz,
    build_track_file,
    detect_track_format,
    parse_kml_points,
    parse_kmz_points,
)
from app.domains.sports.track_service import parse_track_points

KML_NS = "{http://www.opengis.net/kml/2.2}"


def kml_doc(body: str, *, ns: str | None = "http://www.opengis.net/kml/2.2", decl: str = '<?xml version="1.0" encoding="UTF-8"?>') -> bytes:
    xmlns = f' xmlns="{ns}"' if ns else ""
    return f"{decl}<kml{xmlns}><Document>{body}</Document></kml>".encode()


def kmz_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return buf.getvalue()


# ---------- build_kml / build_kmz ----------


def test_build_kml_single_segment_is_one_line_string():
    xml = build_kml("爱心路线", [[(22.5, 114.05, 10.0), (22.5001, 114.0501, None)]],
                    description="相似度 77%")
    root = ET.fromstring(xml)
    assert xml.startswith("<?xml") and root.tag == KML_NS + "kml"
    assert root.find(f"{KML_NS}Document/{KML_NS}name").text == "爱心路线"
    assert root.find(f"{KML_NS}Document/{KML_NS}description").text == "相似度 77%"
    placemark = root.find(f"{KML_NS}Document/{KML_NS}Placemark")
    assert placemark.find(f"{KML_NS}MultiGeometry") is None  # 单段不包 MultiGeometry
    coords = placemark.find(f"{KML_NS}LineString/{KML_NS}coordinates").text
    # KML 坐标是 lon,lat[,ele]（经度在前），海拔缺失只写两段
    assert coords == "114.050000,22.500000,10 114.050100,22.500100"
    assert placemark.find(f"{KML_NS}styleUrl").text == "#track"
    assert root.find(f"{KML_NS}Document/{KML_NS}Style/{KML_NS}LineStyle/{KML_NS}color").text == "ff50f1a4"


def test_build_kml_multiple_segments_share_one_placemark():
    xml = build_kml("t", [[(1.0, 2.0, 420.5), (1.1, 2.1, -3.25)], [(1.1, 2.1, 0.0), (1.2, 2.2, 1000.0)]])
    lines = ET.fromstring(xml).findall(f"{KML_NS}Document/{KML_NS}Placemark/{KML_NS}MultiGeometry/{KML_NS}LineString")
    assert [len(l) for l in lines] == [2, 2]  # 每个 LineString = tessellate + coordinates
    assert [c.text for c in (l.find(f"{KML_NS}coordinates") for l in lines)] == [
        "2.000000,1.000000,420.5 2.100000,1.100000,-3.25",
        "2.100000,1.100000,0 2.200000,1.200000,1000",  # 海拔去多余 0，不用科学计数法
    ]
    # 没给描述就不写 <description>
    assert ET.fromstring(xml).find(f"{KML_NS}Document/{KML_NS}description") is None


def test_build_kml_escapes_text_and_requires_points():
    xml = build_kml('a<b & "c"\x01d', [[(0.0, 0.0, None), (0.001, 0.0, None)]], description="x & y")
    root = ET.fromstring(xml)
    assert root.find(f"{KML_NS}Document/{KML_NS}name").text == 'a<b & "c"d'  # 转义可回读，控制字符剔除
    assert root.find(f"{KML_NS}Document/{KML_NS}description").text == "x & y"
    with pytest.raises(ValueError):
        build_kml("t", [])
    with pytest.raises(ValueError):
        build_kml("t", [[(95.0, 0.0, None), (float("nan"), 1.0, None)]])  # 位置非法的点全丢


def test_build_kmz_is_zip_containing_doc_kml():
    data = build_kmz("爱心路线", [[(22.5, 114.05, None), (22.5001, 114.0501, None)]])
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.namelist() == ["doc.kml"]
        root = ET.fromstring(zf.read("doc.kml"))
    assert root.find(f"{KML_NS}Document/{KML_NS}name").text == "爱心路线"


def test_build_track_file_dispatch():
    segs = [[(22.5, 114.05, 10.0), (22.5001, 114.0501, None)]]
    gpx, gpx_type = build_track_file("gpx", "t", segs, description="d")
    assert gpx_type == "application/gpx+xml" and gpxpy.parse(gpx).creator == "ganluluo"
    kml, kml_type = build_track_file("kml", "t", segs, description="d")
    assert kml_type == KML_MEDIA_TYPE == "application/vnd.google-earth.kml+xml"
    assert ET.fromstring(kml).find(f"{KML_NS}Document/{KML_NS}description").text == "d"
    kmz, kmz_type = build_track_file("kmz", "t", segs)
    assert kmz_type == KMZ_MEDIA_TYPE == "application/vnd.google-earth.kmz"
    assert kmz[:2] == b"PK" and isinstance(kmz, bytes)
    assert set(TRACK_FORMATS) == {"gpx", "kml", "kmz"}
    assert [TRACK_FORMATS[f].ext for f in TRACK_FORMATS] == ["gpx", "kml", "kmz"]
    with pytest.raises(ValueError):
        build_track_file("tcx", "t", segs)


def test_attachment_headers_with_other_extension():
    disp = attachment_headers("爱心路线", ext="kmz")["Content-Disposition"]
    assert "filename*=UTF-8''%E7%88%B1%E5%BF%83%E8%B7%AF%E7%BA%BF.kmz" in disp and disp.count(".kmz") == 2
    assert attachment_headers("a.kml")["Content-Disposition"].count(".kml") == 2
    assert "route.gpx" in attachment_headers("", ext="gpx")["Content-Disposition"]


# ---------- detect_track_format / decode ----------


def test_detect_track_format_by_content():
    assert detect_track_format(kmz_bytes({"doc.kml": b"<kml/>"})) == "kmz"
    assert detect_track_format(kml_doc("")) == "kml"
    # 带命名空间前缀 / BOM / 大小写 / 前置注释的 KML 都认得出
    assert detect_track_format(b'<?xml version="1.0"?><k:kml xmlns:k="http://www.opengis.net/kml/2.2"/>') == "kml"
    assert detect_track_format(b"\xef\xbb\xbf<?xml version='1.0'?><KML></KML>") == "kml"
    assert detect_track_format(b"<!-- made by x -->\n<kml></kml>") == "kml"
    assert detect_track_format(b'<?xml version="1.0"?><gpx creator="c"></gpx>') == "gpx"
    assert detect_track_format(b"this is not xml") == "gpx"  # 兜底交给 GPX 解析报错
    assert detect_track_format(b"") == "gpx"


def test_parse_kml_line_string_polygon_and_order():
    kml = kml_doc(
        "<Placemark><LineString><coordinates>\n114.05,22.54,10\n114.06,22.55,20\n</coordinates></LineString></Placemark>"
        "<Placemark><Polygon><outerBoundaryIs><LinearRing><coordinates>114.10,22.60,5 114.11,22.61,6 114.10,22.60,5"
        "</coordinates></LinearRing></outerBoundaryIs>"
        "<innerBoundaryIs><LinearRing><coordinates>114.12,22.62,7 114.13,22.63,8</coordinates>"
        "</LinearRing></innerBoundaryIs></Polygon></Placemark>"
        "<Placemark><LineString><coordinates>114.20,22.70 114.21,22.71</coordinates></LineString></Placemark>"
    )
    assert parse_kml_points(kml) == [
        (22.54, 114.05, 10.0), (22.55, 114.06, 20.0),  # 文档顺序
        (22.60, 114.10, 5.0), (22.61, 114.11, 6.0), (22.60, 114.10, 5.0),  # 只要外环，内环（洞）不算轨迹
        (22.70, 114.20, None), (22.71, 114.21, None),  # 无海拔
    ]


def test_parse_kml_skips_points_and_reads_gx_track():
    kml = kml_doc(
        "<Placemark><Point><coordinates>114.00,22.00,0</coordinates></Point></Placemark>"  # 地标点不是轨迹
        '<Placemark xmlns:gx="http://www.google.com/kml/ext/2.2"><gx:Track>'
        "<when>2020-01-01T00:00:00Z</when><when>2020-01-01T00:01:00Z</when>"
        "<gx:coord>114.05 22.54 30.5</gx:coord><gx:coord>114.06 22.55</gx:coord>"
        "</gx:Track></Placemark>"
    )
    assert parse_kml_points(kml) == [(22.54, 114.05, 30.5), (22.55, 114.06, None)]


def test_parse_kml_skips_invalid_coordinates():
    kml = kml_doc(
        "<Placemark><LineString><coordinates>abc,1,2 114.05,22.54,10 114.06 91.0,114.07 114.08,22.58,x"
        " 114.09,22.59,1e3 114.10,22.60,</coordinates></LineString></Placemark>"
    )
    assert parse_kml_points(kml) == [
        (22.54, 114.05, 10.0),
        (22.58, 114.08, None),  # 非法海拔按无海拔
        (22.59, 114.09, 1000.0),
        (22.60, 114.10, None),  # 末尾空海拔段
    ]


def test_parse_kml_honours_declared_encoding():
    body = '<Placemark><LineString><coordinates>114.05,22.54,10 114.06,22.55,20</coordinates></LineString></Placemark>'
    expected = [(22.54, 114.05, 10.0), (22.55, 114.06, 20.0)]
    # 中文工具常见：声明 GB2312、实际含 GBK 扩展字符（"嘅"不在 GB2312 里）→ 升级到 GB18030 解
    gbk = ('<?xml version="1.0" encoding="GB2312"?><kml><name>路线嘅</name><Document>'
           f"{body}</Document></kml>").encode("gb18030")
    assert parse_kml_points(gbk) == expected
    # 带 BOM 的 UTF-16
    utf16 = f'<?xml version="1.0"?><kml><name>路线</name><Document>{body}</Document></kml>'.encode("utf-16")
    assert parse_kml_points(utf16) == expected
    # 未知编码 / 声明与实际不符 → 可读错误而非 500
    with pytest.raises(ValueError, match="编码"):
        parse_kml_points(b'<?xml version="1.0" encoding="no-such-codec"?><kml/>')
    with pytest.raises(ValueError, match="编码"):
        parse_kml_points('<?xml version="1.0" encoding="ascii"?><kml><name>路线</name></kml>'.encode())


def test_parse_kml_rejects_doctype_and_malformed_xml():
    for evil in (
        b'<?xml version="1.0"?><!DOCTYPE kml [<!ENTITY a "aaaa">]><kml/>',
        b'<?xml version="1.0"?><!doctype kml><kml/>',
        b'<?xml version="1.0"?><kml><!ENTITY b "x"/></kml>',
    ):
        with pytest.raises(ValueError, match="DOCTYPE"):
            parse_kml_points(evil)
    with pytest.raises(ValueError, match="KML 解析失败"):
        parse_kml_points(b"<kml><Placemark><LineString>")  # 未闭合


# ---------- KMZ ----------


def test_parse_kmz_reads_kml_members_only():
    inner = kml_doc("<Placemark><LineString><coordinates>114.05,22.54,10 114.06,22.55,20</coordinates></LineString></Placemark>", ns=None)
    later = kml_doc("<Placemark><LineString><coordinates>114.10,22.60 114.11,22.61</coordinates></LineString></Placemark>", ns=None)
    data = kmz_bytes({
        "doc.kml": inner,
        "__MACOSX/._doc.kml": b"junk that is not kml",
        "readme.txt": b"ignore me",
        "layers/": b"",
        "layers/b.kml": later,
    })
    assert parse_kmz_points(data) == [
        (22.54, 114.05, 10.0), (22.55, 114.06, 20.0), (22.60, 114.10, None), (22.61, 114.11, None)]


def test_parse_kmz_errors_are_readable():
    with pytest.raises(ValueError, match="不是有效的压缩包"):
        parse_kmz_points(b"PK\x03\x04not really a zip")
    with pytest.raises(ValueError, match="没有 .kml"):
        parse_kmz_points(kmz_bytes({"readme.txt": b"x"}))
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_kmz_points(kmz_bytes({"doc.kml": b'<?xml version="1.0"?><!DOCTYPE kml><kml/>'}))
    _expect_oversized()


def _expect_oversized():
    data = kmz_bytes({"big.kml": kml_doc("<Placemark><LineString><coordinates>" + "114.05,22.54 " * 200 + "</coordinates></LineString></Placemark>", ns=None)})
    old = track_format._MAX_KMZ_MEMBER_BYTES
    track_format._MAX_KMZ_MEMBER_BYTES = 200
    try:
        with pytest.raises(ValueError, match="解压后过大"):
            parse_kmz_points(data)
    finally:
        track_format._MAX_KMZ_MEMBER_BYTES = old


def test_parse_kmz_encrypted_member(monkeypatch):
    data = kmz_bytes({"doc.kml": kml_doc("", ns=None)})
    # 真加密的 zip 要密码表才能构造：直接让读取成员抛 zipfile 对加密成员的原始错误
    def _encrypted(self, *args, **kwargs):
        raise RuntimeError("File doc.kml is encrypted, password required for extraction")

    monkeypatch.setattr(zipfile.ZipFile, "open", _encrypted)
    with pytest.raises(ValueError, match="加密"):
        parse_kmz_points(data)


def test_parse_kmz_corrupted_member(monkeypatch):
    data = kmz_bytes({"doc.kml": kml_doc("", ns=None)})

    def _corrupted(self, *args, **kwargs):
        raise zipfile.BadZipFile("Bad CRC-32 for file 'doc.kml'")

    monkeypatch.setattr(zipfile.ZipFile, "open", _corrupted)
    with pytest.raises(ValueError, match="损坏"):
        parse_kmz_points(data)


def test_parse_kmz_rejects_too_many_members(monkeypatch):
    data = kmz_bytes({f"layers/{i}.kml": kml_doc("", ns=None) for i in range(3)})
    monkeypatch.setattr(track_format, "_MAX_KMZ_MEMBERS", 2)
    with pytest.raises(ValueError, match="文件过多"):
        parse_kmz_points(data)


def test_parse_kml_rejects_oversized_document(monkeypatch):
    monkeypatch.setattr(track_format, "_MAX_KML_BYTES", 10)
    with pytest.raises(ValueError, match="过大"):
        parse_kml_points(kml_doc(""))


# ---------- parse_track_points（导入总入口） ----------


def test_parse_track_points_all_formats():
    assert parse_track_points("<gpx/>") == []  # str 输入视为 GPX 文本（兼容旧调用）
    gpx = b'\xef\xbb\xbf<?xml version="1.0"?><gpx creator="c"><trk><trkseg><trkpt lat="22.5" lon="114.05"/></trkseg></trk></gpx>'
    assert parse_track_points(gpx) == [(22.5, 114.05, None)]  # BOM 的 GPX 字节
    assert parse_track_points(kml_doc("<Placemark><LineString><coordinates>114.05,22.54</coordinates></LineString></Placemark>")) == [(22.54, 114.05, None)]
    assert parse_track_points(kmz_bytes({"doc.kml": kml_doc("<Placemark><LineString><coordinates>114.05,22.54</coordinates></LineString></Placemark>", ns=None)})) == [(22.54, 114.05, None)]
    # GPX 必须是 UTF-8 文本
    with pytest.raises(ValueError, match="UTF-8"):
        parse_track_points(b"\xff\xfe not utf8")
