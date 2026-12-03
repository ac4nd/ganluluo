"""M4.5 Task 2：POST /tracks GPX 上传管线（同步处理）。

GPX 夹具复用 test_track_service 的模块级 GPX 常量；上传目录 monkeypatch 到
tmp_path（同 test_track_store 先例），不污染真实 backend/uploads/。
测试用户一律 register_and_login（无字面量凭据）。
"""

import io
import textwrap
import zipfile

import pytest
from sqlalchemy import select

from app.domains.sports import track_store
from app.models.route import Route
from app.models.track import RouteTrack
from app.seeds.seed_routes import seed_routes

from .test_auth_login import register_and_login
from .test_track_service import GPX

SINGLE_POINT_GPX = textwrap.dedent("""\
    <?xml version="1.0" encoding="UTF-8"?>
    <gpx version="1.1" creator="test">
      <trk><name>one</name><trkseg>
        <trkpt lat="30.1200" lon="118.8200"><ele>420</ele></trkpt>
      </trkseg></trk>
    </gpx>
    """)

# 与 GPX 夹具同样三个点（KML 坐标是 lon,lat,ele，经度在前）
KML = textwrap.dedent("""\
    <?xml version="1.0" encoding="UTF-8"?>
    <kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark><LineString><coordinates>
    118.8200,30.1200,420
    118.8250,30.1250,520
    118.8300,30.1300,620
    </coordinates></LineString></Placemark></Document></kml>
    """)


def kmz(members: dict[str, bytes] | None = None) -> bytes:
    """仅含 doc.kml（默认为 KML 夹具）的 KMZ 字节。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in (members or {"doc.kml": KML.encode()}).items():
            zf.writestr(name, content)
    return buf.getvalue()


@pytest.fixture()
def tmp_tracks_dir(tmp_path, monkeypatch):
    # 存储目录指到临时路径，测试不污染真实 backend/uploads/
    d = tmp_path / "tracks"
    monkeypatch.setattr(track_store, "uploads_dir", d)
    return d


async def _auth(client, email: str) -> dict[str, str]:
    tokens = await register_and_login(client, email=email)
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def _upload_body(content: bytes, filename: str = "a.gpx") -> dict:
    return {"files": {"file": (filename, content, "application/gpx+xml")},
            "data": {"name": "测试轨迹", "region": "云南", "sport": "hiking"}}


async def _assert_no_rows(db, tmp_tracks_dir) -> None:
    assert (await db.execute(select(Route))).scalars().all() == []
    assert (await db.execute(select(RouteTrack))).scalars().all() == []
    assert list(tmp_tracks_dir.glob("*.gpx")) == []  # 校验失败也不落盘


async def test_upload_201_full_contract(client, db, tmp_tracks_dir):
    await seed_routes(db)
    h = await _auth(client, "track@b.com")
    r = await client.post("/tracks", headers=h, **_upload_body(GPX.encode("utf-8")))
    assert r.status_code == 201
    body = r.json()
    # TrackOut 契约：TrackSummary + 两 id，不多不少
    assert set(body) == {"route_id", "track_id", "points", "distance_km",
                         "climb_m", "difficulty", "clarity"}
    assert body["route_id"] > 0 and body["track_id"] > 0
    assert body["points"] == 5  # 原始点数
    assert body["distance_km"] > 0
    assert body["climb_m"] >= 90
    assert 1 <= body["difficulty"] <= 5
    assert body["clarity"] in {"low", "mid", "high"}

    # DB 断言（expire 强制从库重读，排除会话缓存干扰）
    db.expire_all()
    route = await db.get(Route, body["route_id"])
    assert route is not None
    assert route.status == "draft"
    assert route.sport == "hiking"
    assert route.duration_h == 0.0 and route.terrain == []  # 中性占位
    assert route.distance_km == body["distance_km"] and route.climb_m == body["climb_m"]
    assert route.difficulty == body["difficulty"] and route.clarity == body["clarity"]
    assert route.track_points and route.elevation  # process_track 已覆盖
    rt = (await db.execute(select(RouteTrack))).scalar_one()
    assert rt.route_id == body["route_id"]
    assert rt.processed is True
    assert rt.points == 5
    assert rt.gpx_object.startswith("tracks/") and rt.gpx_object.endswith(".gpx")

    # 草稿不进公开列表
    published = (await client.get("/routes")).json()
    assert published and all(row["id"] != body["route_id"] for row in published)

    # 文件落盘可读回（走 read_track_text 白名单校验 + 物理读取）
    assert track_store.read_track_text(rt.gpx_object) == GPX


async def test_upload_wrong_suffix_422(client, db, tmp_tracks_dir):
    h = await _auth(client, "suffix@b.com")
    r = await client.post("/tracks", headers=h, **_upload_body(GPX.encode("utf-8"), "a.txt"))
    assert r.status_code == 422
    assert r.json()["detail"] == "仅支持 .gpx / .kml / .kmz 文件"
    await _assert_no_rows(db, tmp_tracks_dir)


async def test_upload_over_5mb_422(client, db, tmp_tracks_dir):
    # 大小校验先于解析：5MB+1 的非 XML 内容直接命中大小分支
    h = await _auth(client, "big@b.com")
    r = await client.post(
        "/tracks", headers=h, **_upload_body(b"\x00" * (5 * 1024 * 1024 + 1))
    )
    assert r.status_code == 422
    assert r.json()["detail"] == "轨迹文件超过 5MB 上限"
    await _assert_no_rows(db, tmp_tracks_dir)


async def test_upload_non_utf8_422(client, db, tmp_tracks_dir):
    # \xff 非法 UTF-8：解码分支先于解析失败
    h = await _auth(client, "utf8@b.com")
    r = await client.post("/tracks", headers=h, **_upload_body(b"\xff\xfe not utf8"))
    assert r.status_code == 422
    assert r.json()["detail"] == "文件必须是 UTF-8 编码的文本"
    await _assert_no_rows(db, tmp_tracks_dir)


async def test_upload_unparseable_422(client, db, tmp_tracks_dir):
    h = await _auth(client, "bad@b.com")
    r = await client.post("/tracks", headers=h, **_upload_body(b"this is not xml"))
    assert r.status_code == 422
    assert r.json()["detail"].startswith("GPX 解析失败")
    await _assert_no_rows(db, tmp_tracks_dir)


async def test_upload_single_point_422(client, db, tmp_tracks_dir):
    h = await _auth(client, "one@b.com")
    r = await client.post("/tracks", headers=h, **_upload_body(SINGLE_POINT_GPX.encode("utf-8")))
    assert r.status_code == 422
    assert r.json()["detail"] == "轨迹点不足"
    await _assert_no_rows(db, tmp_tracks_dir)


async def test_upload_unauthorized_401(client, tmp_tracks_dir):
    r = await client.post("/tracks", **_upload_body(GPX.encode("utf-8")))
    assert r.status_code == 401


async def test_upload_missing_file_404(client, db, tmp_tracks_dir, monkeypatch):
    # 防御性转换：落盘后读回缺失 → 404（同步流程本不会触发）。
    # 与校验失败不同：GPX 已落盘，但任何 DB 行都不该留下。
    def _missing(key: str) -> str:
        raise FileNotFoundError(key)

    monkeypatch.setattr(track_store, "read_track_bytes", _missing)
    h = await _auth(client, "gone@b.com")
    r = await client.post("/tracks", headers=h, **_upload_body(GPX.encode("utf-8")))
    assert r.status_code == 404
    assert (await db.execute(select(Route))).scalars().all() == []
    assert (await db.execute(select(RouteTrack))).scalars().all() == []
    assert list(tmp_tracks_dir.glob("*.gpx"))  # 文件已写，读回失败在落库前拦截


# ---------- KML / KMZ：与 GPX 同一条管线，解析按内容识别格式 ----------


async def test_upload_kml_and_kmz_201(client, db, tmp_tracks_dir):
    """KML / KMZ 与 GPX 走同一条管线：原文件按上传格式落盘，点被同样解析入库。"""
    h = await _auth(client, "kml@b.com")
    r = await client.post("/tracks", headers=h, **_upload_body(KML.encode(), "line.kml"))
    assert r.status_code == 201
    body = r.json()
    assert body["points"] == 3 and body["climb_m"] == 200  # 与 GPX 夹具同样的三个点
    db.expire_all()
    rt = await db.get(RouteTrack, body["track_id"])
    route = await db.get(Route, body["route_id"])
    assert rt is not None and rt.gpx_object.endswith(".kml") and rt.points == 3 and rt.processed is True
    assert track_store.read_track_text(rt.gpx_object) == KML  # 原样落盘
    assert route is not None and len(route.track_points) == 2 and route.climb_m == 200  # 简化后 2 点

    data = kmz()
    r = await client.post("/tracks", headers=h, **_upload_body(data, "line.kmz"))
    assert r.status_code == 201
    body2 = r.json()
    assert body2["points"] == 3 and body2["climb_m"] == 200
    db.expire_all()
    rt2 = await db.get(RouteTrack, body2["track_id"])
    assert rt2 is not None and rt2.gpx_object.endswith(".kmz")
    assert track_store.read_track_bytes(rt2.gpx_object) == data
    assert sorted(p.suffix for p in tmp_tracks_dir.iterdir()) == [".kml", ".kmz"]


async def test_upload_format_follows_content_not_suffix(client, db, tmp_tracks_dir):
    """后缀写错也能传：内容是 KML、文件名叫 .gpx → 按 KML 解析并按 .kml 落盘。"""
    h = await _auth(client, "suffix-lie@b.com")
    r = await client.post("/tracks", headers=h, **_upload_body(KML.encode(), "line.gpx"))
    assert r.status_code == 201
    rt = await db.get(RouteTrack, r.json()["track_id"])
    assert rt is not None and rt.gpx_object.endswith(".kml")


@pytest.mark.parametrize("filename,content,prefix", [
    ("a.kml", b"<kml><Placemark><LineString>", "KML 解析失败"),
    ("a.kml", b'<?xml version="1.0"?><!DOCTYPE kml [<!ENTITY a "x">]><kml/>', "KML 解析失败"),
    ("a.gpx", b"this is not xml", "GPX 解析失败"),
])
async def test_upload_unparseable_422_names_format(client, db, tmp_tracks_dir, filename, content, prefix):
    h = await _auth(client, "unparseable@b.com")
    r = await client.post("/tracks", headers=h, **_upload_body(content, filename))
    assert r.status_code == 422
    assert r.json()["detail"].startswith(prefix)
    await _assert_no_rows(db, tmp_tracks_dir)


async def test_upload_kmz_errors_422(client, db, tmp_tracks_dir):
    h = await _auth(client, "bad-kmz@b.com")
    # 不是 zip / 包里没有 .kml / 包里的 KML 解析不了：都挡在落盘之前
    for content, message in [
        (b"PK\x03\x04 not really a zip", "KMZ 不是有效的压缩包"),
        (kmz({"readme.txt": b"x"}), "KMZ 内没有 .kml 文件"),
        (kmz({"doc.kml": b"<kml>"}), "KML 解析失败"),
    ]:
        r = await client.post("/tracks", headers=h, **_upload_body(content, "a.kmz"))
        assert r.status_code == 422, message
        assert message in r.json()["detail"]
    await _assert_no_rows(db, tmp_tracks_dir)
