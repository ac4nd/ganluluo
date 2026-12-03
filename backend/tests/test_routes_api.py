import io
import re
import zipfile
from datetime import UTC, datetime, timedelta

import gpxpy
import pytest
from sqlalchemy import update

from app.domains.sports import track_store
from app.models.route import Route
from app.models.track import RouteTrack
from app.seeds.seed_routes import seed_routes

from .test_auth_login import register_and_login
from .test_track_service import GPX
from .test_tracks_api import KML, kmz


async def test_list_with_filters(client, db):
    await seed_routes(db)
    r = await client.get("/routes", params={"sport": "hiking", "difficulty_max": 3})
    assert r.status_code == 200
    names = {x["name"] for x in r.json()}
    assert "虎跳峡高路徒步（一日精华段）" in names
    assert "五台山顺朝（三天两夜大朝台）" not in names


async def test_region_filter_matches_route_name(client, db):
    # "雨崩"只出现在路线名（region 列是"云南迪庆州德钦县·梅里雪山"），
    # region 过滤按 region 列 OR name 列匹配后命中
    await seed_routes(db)
    r = await client.get("/routes", params={"region": "雨崩"})
    assert r.status_code == 200
    names = {x["name"] for x in r.json()}
    assert names == {"雨崩徒步（神瀑+冰湖精华线）"}


async def test_region_filter_still_matches_region_column(client, db):
    # 回归保护：region 列词（"迪庆"）仍命中雨崩线 + 虎跳峡线
    await seed_routes(db)
    r = await client.get("/routes", params={"region": "迪庆"})
    assert r.status_code == 200
    names = {x["name"] for x in r.json()}
    assert names == {"雨崩徒步（神瀑+冰湖精华线）", "虎跳峡高路徒步（一日精华段）"}


async def test_region_filter_no_match_returns_empty(client, db):
    await seed_routes(db)
    r = await client.get("/routes", params={"region": "不存在的地区"})
    assert r.status_code == 200
    assert r.json() == []


async def test_get_detail(client, db):
    await seed_routes(db)
    r = await client.get("/routes/1")
    assert r.status_code == 200
    body = r.json()
    assert body["name"].startswith("雨崩")
    assert isinstance(body["elevation"], list)
    assert body["track_points"] is None  # 种子路线无轨迹


async def test_detail_exposes_track_points_after_upload(client, db):
    """F-3：上传处理后详情暴露 track_points（08 高程折线/3D 飞行数据源）。"""
    await seed_routes(db)
    await client.post("/routes/1/track", content=GPX.encode(),
                      headers={"Content-Type": "text/plain"})
    r = await client.get("/routes/1")
    assert r.status_code == 200
    pts = r.json()["track_points"]
    assert pts and all(set(p) == {"lat", "lon", "ele"} for p in pts)


async def test_get_detail_404(client, db):
    r = await client.get("/routes/999")
    assert r.status_code == 404


async def test_track_upload_updates_route(client, db):
    await seed_routes(db)
    r = await client.post("/routes/1/track", content=GPX.encode(), headers={"Content-Type": "text/plain"})
    assert r.status_code == 200
    assert r.json()["distance_km"] > 0


async def test_track_upload_404(client, db):
    r = await client.post("/routes/999/track", content=b"<gpx/>", headers={"Content-Type": "text/plain"})
    assert r.status_code == 404


async def test_create_requires_auth(client, db):
    r = await client.post("/routes", json={"name": "n", "region": "r", "sport": "hiking",
                                           "difficulty": 2, "distance_km": 5.0, "climb_m": 100})
    assert r.status_code == 401


async def test_create_ok_and_detail(client, db):
    tokens = await register_and_login(client, email="cr@b.com")
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    body = {"name": "新测试线", "region": "测试区域", "sport": "hiking",
            "difficulty": 2, "distance_km": 5.0, "climb_m": 100,
            "start_lat": 30.0, "start_lon": 119.0}
    r = await client.post("/routes", json=body, headers=h)
    assert r.status_code == 201
    rid = r.json()["id"]
    r = await client.get(f"/routes/{rid}")
    assert r.status_code == 200 and r.json()["name"] == "新测试线"
    assert r.json()["elevation"] == [] and r.json()["warning"] is None


async def test_track_malformed_body_422(client, db):
    await seed_routes(db)
    r = await client.post("/routes/1/track", content=b"", headers={"Content-Type": "text/plain"})
    assert r.status_code == 422


# ---------- M8.6：created_after 时间过滤 + sort 排序 ----------


async def test_created_after_filters_old_route(client, db):
    """手动把 route 2 的 created_at 改到 30 天前；created_after=今天只回新线。"""
    await seed_routes(db)
    days_ago = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=30)
    await db.execute(update(Route).where(Route.id == 2).values(created_at=days_ago))
    await db.commit()
    today = datetime.now(UTC).date().isoformat()
    r = await client.get("/routes", params={"created_after": today})
    assert r.status_code == 200
    ids = {x["id"] for x in r.json()}
    assert 1 in ids and 2 not in ids


async def test_created_after_old_date_combines_with_region(client, db):
    """下界早于所有路线时不过滤，且可与既有 region 参数叠加。"""
    await seed_routes(db)
    r = await client.get("/routes", params={"created_after": "2020-01-01", "region": "云南"})
    assert r.status_code == 200
    assert {x["id"] for x in r.json()} == {1, 2}


async def test_sort_new_desc(client, db):
    """sort=new 按 created_at 降序：显式把 6 条种子线错开（id 越大越新）。"""
    await seed_routes(db)
    now = datetime.now(UTC).replace(tzinfo=None)
    for i in range(1, 7):
        await db.execute(update(Route).where(Route.id == i)
                         .values(created_at=now - timedelta(minutes=10 - i)))
    await db.commit()
    r = await client.get("/routes", params={"sort": "new"})
    assert r.status_code == 200
    assert [x["id"] for x in r.json()] == [6, 5, 4, 3, 2, 1]


async def test_sort_points_tracked_route_first(client, db):
    """sort=points：上传过轨迹（5 点）的 route 1 排最前，无轨迹种子线排后。"""
    await seed_routes(db)
    r = await client.post("/routes/1/track", content=GPX.encode(), headers={"Content-Type": "text/plain"})
    assert r.status_code == 200
    r = await client.get("/routes", params={"sort": "points"})
    assert r.status_code == 200
    ids = [x["id"] for x in r.json()]
    assert ids[0] == 1
    assert set(ids) == set(range(1, 7))  # 全量仍在，只是排序变化


async def test_created_after_bad_format_422(client, db):
    r = await client.get("/routes", params={"created_after": "2026/01/02"})
    assert r.status_code == 422
    assert r.json()["detail"] == "时间格式应为 YYYY-MM-DD"


async def test_sort_invalid_value_422(client, db):
    r = await client.get("/routes", params={"sort": "hot"})
    assert r.status_code == 422
    assert r.json()["detail"] == "非法排序方式"


# ---------- M8.7 I-1：limit/offset 分页（1141 条实化后移动端限量拉取） ----------


async def test_limit_returns_subset(client, db):
    """limit=3 只回前 3 条（默认 id 升序），默认 limit=50 下 6 条种子不受影响。"""
    await seed_routes(db)
    r = await client.get("/routes", params={"limit": 3})
    assert r.status_code == 200
    assert [x["id"] for x in r.json()] == [1, 2, 3]


async def test_offset_pages_disjoint(client, db):
    """limit=3 offset=0/3 两页连续无重叠：合起来即全量 6 条。"""
    await seed_routes(db)
    p1 = (await client.get("/routes", params={"limit": 3, "offset": 0})).json()
    p2 = (await client.get("/routes", params={"limit": 3, "offset": 3})).json()
    assert [x["id"] for x in p1] == [1, 2, 3]
    assert [x["id"] for x in p2] == [4, 5, 6]
    assert not ({x["id"] for x in p1} & {x["id"] for x in p2})


async def test_limit_zero_422(client, db):
    """limit=0 违反 ge=1 约束 → FastAPI 422。"""
    r = await client.get("/routes", params={"limit": 0})
    assert r.status_code == 422


async def test_offset_beyond_end_returns_empty(client, db):
    """offset 越界返回空数组而非报错（前端据此判定 hasMore=False）。"""
    await seed_routes(db)
    r = await client.get("/routes", params={"limit": 20, "offset": 100})
    assert r.status_code == 200
    assert r.json() == []


async def test_sort_points_paginates_after_python_sort(client, db):
    """sort=points：全量 python 排序后切页，跨页顺序仍连续（第一页头一条是有轨迹的 route 1）。"""
    await seed_routes(db)
    r = await client.post("/routes/1/track", content=GPX.encode(),
                          headers={"Content-Type": "text/plain"})
    assert r.status_code == 200
    p1 = (await client.get("/routes", params={"sort": "points", "limit": 2})).json()
    p2 = (await client.get("/routes", params={"sort": "points", "limit": 2, "offset": 2})).json()
    assert [x["id"] for x in p1] == [1, 2]
    assert [x["id"] for x in p2] == [3, 4]
    assert not ({x["id"] for x in p1} & {x["id"] for x in p2})


async def test_service_list_routes_default_no_pagination(db):
    """service 层 limit 缺省不分页：assistant 检索（tools.search_routes_for）
    依赖全量候选集，HTTP 默认页大小不能下沉到 service。"""
    await seed_routes(db)
    from app.domains.sports import route_service
    rows = await route_service.list_routes(db)
    assert len(rows) == 6


# ---------- GPX 导出：GET /routes/{id}/gpx ----------


@pytest.fixture()
def tmp_tracks_dir(tmp_path, monkeypatch):
    # 上传目录指到临时路径（同 test_tracks_api），原始文件测试不污染真实 backend/uploads/
    d = tmp_path / "tracks"
    monkeypatch.setattr(track_store, "uploads_dir", d)
    return d


async def _upload_track(client, name: str, email: str, *, filename: str = "a.gpx",
                        content: bytes | None = None) -> int:
    """走真实的 POST /tracks 管线：落原始文件 + route/route_tracks 两行，返回 route_id。"""
    tokens = await register_and_login(client, email=email)
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    r = await client.post(
        "/tracks", headers=h,
        files={"file": (filename, GPX.encode("utf-8") if content is None else content,
                        "application/octet-stream")},
        data={"name": name, "region": "云南", "sport": "hiking"})
    assert r.status_code == 201
    return int(r.json()["route_id"])


async def test_export_gpx_generated_from_track_points(client, db):
    """/routes/{id}/track 只落简化点、不落文件：由 track_points 生成单段 GPX（带海拔）。"""
    await seed_routes(db)
    r = await client.post("/routes/1/track", content=GPX.encode(),
                          headers={"Content-Type": "text/plain"})
    assert r.status_code == 200
    r = await client.get("/routes/1/gpx")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/gpx+xml")
    assert "filename*=UTF-8''" in r.headers["content-disposition"]
    track = gpxpy.parse(r.text).tracks[0]
    assert track.name == "雨崩徒步（神瀑+冰湖精华线）"
    pts = track.segments[0].points
    assert len(pts) >= 2 and all(p.elevation is not None for p in pts)
    assert (pts[0].latitude, pts[0].longitude) == (30.12, 118.82)


async def _publish(db, rid: int) -> None:
    """POST /tracks 落的是草稿（管理端发布）；测试直接置为已发布。"""
    route = await db.get(Route, rid)
    assert route is not None
    route.status = "published"
    await db.commit()


async def test_export_gpx_returns_uploaded_file_verbatim(client, db, tmp_tracks_dir):
    """已发布路线：原样返回上传的那份文件（含用户自己的时间戳/元数据）；
    全中文路线名走 ASCII 兜底 + RFC 5987 的 UTF-8 文件名。"""
    rid = await _upload_track(client, "原始轨迹", "verbatim-dl@b.com")
    await _publish(db, rid)
    r = await client.get(f"/routes/{rid}/gpx")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/gpx+xml")
    assert r.text == GPX
    assert r.headers["content-disposition"] == (
        'attachment; filename="route.gpx"; filename*=UTF-8\'\'%E5%8E%9F%E5%A7%8B%E8%BD%A8%E8%BF%B9.gpx')


async def test_export_gpx_draft_uses_track_points_not_original(client, db, tmp_tracks_dir):
    """草稿（未审核）不外发原始文件——它可能带作者/时间戳等元数据，而按 id 访问
    是公开的；只给库内简化点（与详情接口已暴露的信息一致）。"""
    rid = await _upload_track(client, "草稿轨迹", "draft-dl@b.com")
    r = await client.get(f"/routes/{rid}/gpx")
    assert r.status_code == 200
    assert r.text != GPX
    track = gpxpy.parse(r.text).tracks[0]
    assert track.name == "草稿轨迹" and len(track.segments[0].points) >= 2


async def test_export_gpx_falls_back_when_file_missing(client, db, tmp_tracks_dir):
    """原始文件丢失（存储被清理/迁移未带文件）时回退到库内简化点，下载不 500。"""
    rid = await _upload_track(client, "原始轨迹", "missing-dl@b.com")
    await _publish(db, rid)
    for f in tmp_tracks_dir.glob("*.gpx"):
        f.unlink()
    r = await client.get(f"/routes/{rid}/gpx")
    assert r.status_code == 200
    track = gpxpy.parse(r.text).tracks[0]
    assert track.name == "原始轨迹" and len(track.segments[0].points) >= 2
    assert r.text != GPX  # 不是原文件，是由 track_points 重新生成的


async def test_export_gpx_404_without_track_or_route(client, db, tmp_tracks_dir):
    await seed_routes(db)
    r = await client.get("/routes/1/gpx")  # 种子线没有轨迹
    assert r.status_code == 404
    assert r.json()["detail"] == "该路线没有可导出的轨迹"
    r = await client.get("/routes/999/gpx")
    assert r.status_code == 404
    assert r.json()["detail"] == "路线不存在"
    assert await db.get(RouteTrack, 1) is None  # 导出不写库


async def test_export_gpx_without_elevation(client, db, tmp_tracks_dir):
    """track_points 没有海拔（库内只有经纬度的路线）：照样可导出，<ele> 省略。"""
    tokens = await register_and_login(client, email="noele-dl@b.com")
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    r = await client.post("/routes", headers=h, json={
        "name": "无海拔线", "region": "测试区域", "sport": "hiking",
        "difficulty": 2, "distance_km": 5.0, "climb_m": 100})
    assert r.status_code == 201
    rid = r.json()["id"]
    route = await db.get(Route, rid)
    route.track_points = [{"lat": 30.0, "lon": 119.0}, {"lat": 30.01, "lon": 119.01}]
    await db.commit()
    r = await client.get(f"/routes/{rid}/gpx")
    assert r.status_code == 200
    pts = gpxpy.parse(r.text).tracks[0].segments[0].points
    assert [(p.latitude, p.longitude, p.elevation) for p in pts] == [
        (30.0, 119.0, None), (30.01, 119.01, None)]


# ---------- KML / KMZ：导入按内容识别格式；导出三种格式 ----------
# 接口层只对 KML 文本做结构断言；KML 文档本身的合法性（可解析、坐标顺序、多段结构）
# 在 test_track_format.py 里用解析器完整验证过。


def assert_kml_document(text: str, name: str) -> list[str]:
    """KML 文本的结构断言：声明 + 命名空间 + 名称 + 一条坐标串；返回坐标 token 列表。"""
    assert text.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert '<kml xmlns="http://www.opengis.net/kml/2.2">' in text
    assert f"<name>{name}</name>" in text
    match = re.search(r"<coordinates>([^<]*)</coordinates>", text)
    assert match is not None, "KML 缺少 <coordinates>"
    return match.group(1).split()


async def test_track_endpoint_accepts_kml_and_kmz(client, db):
    """POST /routes/{id}/track：请求体按内容识别格式；只落简化点，不落原文件行。"""
    await seed_routes(db)
    text = {"Content-Type": "text/plain"}
    r = await client.post("/routes/1/track", content=KML.encode(), headers=text)
    assert r.status_code == 200
    assert r.json()["points"] == 3 and r.json()["climb_m"] == 200
    r = await client.post("/routes/2/track", content=kmz(),
                          headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 200 and r.json()["points"] == 3
    assert await db.get(RouteTrack, 1) is None  # 这个端点不落原文件
    # GPX 必须是 UTF-8 文本（不再按替换字符硬解）
    r = await client.post("/routes/1/track", content=b"\xff\xfe<gpx/>", headers=text)
    assert r.status_code == 422
    assert r.json()["detail"] == "文件必须是 UTF-8 编码的文本"


async def test_export_kml_and_kmz_generated_from_track_points(client, db, tmp_tracks_dir):
    """路线库 KML / KMZ 下载：由简化点生成，坐标 lon,lat[,ele]；404 口径同 GPX。"""
    await seed_routes(db)
    await client.post("/routes/1/track", content=GPX.encode(),
                      headers={"Content-Type": "text/plain"})
    name = "雨崩徒步（神瀑+冰湖精华线）"

    r = await client.get("/routes/1/kml")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/vnd.google-earth.kml+xml"
    assert "filename*=UTF-8''" in r.headers["content-disposition"]
    coords = assert_kml_document(r.text, name)
    assert coords[0].startswith("118.820000,30.120000,")  # 经度在前
    gpx_text = (await client.get("/routes/1/gpx")).text
    assert len(coords) == len(gpxpy.parse(gpx_text).tracks[0].segments[0].points)  # 同一组简化点

    r = await client.get("/routes/1/kmz")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/vnd.google-earth.kmz"
    assert "filename*=UTF-8''" in r.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as archive:
        assert archive.namelist() == ["doc.kml"]
        assert_kml_document(archive.read("doc.kml").decode("utf-8"), name)

    # 没有轨迹 / 不存在：与 GPX 同口径
    r = await client.get("/routes/2/kml")
    assert r.status_code == 404
    assert r.json()["detail"] == "该路线没有可导出的轨迹"
    r = await client.get("/routes/999/kmz")
    assert r.status_code == 404
    assert r.json()["detail"] == "路线不存在"


async def test_export_returns_original_only_for_the_same_format(client, db, tmp_tracks_dir):
    """上传的是 KML：下载 KML 原样返回；下载 GPX / KMZ 由简化点生成（格式不同，不能拿原文件冒充）。"""
    rid = await _upload_track(client, "KML原线", "kml-dl@b.com", filename="a.kml", content=KML.encode())
    await _publish(db, rid)
    r = await client.get(f"/routes/{rid}/kml")
    assert r.status_code == 200 and r.text == KML
    r = await client.get(f"/routes/{rid}/gpx")
    assert r.status_code == 200 and r.text != KML
    assert gpxpy.parse(r.text).tracks[0].name == "KML原线"
    r = await client.get(f"/routes/{rid}/kmz")
    assert r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r.content)) as archive:
        assert archive.namelist() == ["doc.kml"]
        assert_kml_document(archive.read("doc.kml").decode("utf-8"), "KML原线")
