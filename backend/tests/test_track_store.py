import pytest

from app.domains.sports import track_store


@pytest.fixture()
def tmp_tracks_dir(tmp_path, monkeypatch):
    # 存储目录指到临时路径，测试不污染真实 backend/uploads/
    d = tmp_path / "tracks"
    monkeypatch.setattr(track_store, "uploads_dir", d)
    return d


def test_save_read_roundtrip(tmp_tracks_dir):
    content = b"<?xml version='1.0' encoding='UTF-8'?><gpx version='1.1'></gpx>"
    key = track_store.save_track(content)
    assert key.startswith("tracks/") and key.endswith(".gpx")
    assert track_store.read_track_text(key) == content.decode("utf-8")
    assert track_store.read_track_bytes(key) == content


@pytest.mark.parametrize("ext", ["kml", "kmz"])
def test_save_read_other_formats(tmp_tracks_dir, ext):
    content = b"PK\x03\x04binary" if ext == "kmz" else b"<kml/>"
    key = track_store.save_track(content, ext=ext)
    assert key.endswith(f".{ext}") and track_store.read_track_bytes(key) == content
    assert (tmp_tracks_dir / key.removeprefix("tracks/")).read_bytes() == content


def test_save_rejects_unknown_extension(tmp_tracks_dir):
    with pytest.raises(ValueError):
        track_store.save_track(b"<x/>", ext="txt")
    assert not tmp_tracks_dir.exists()  # 扩展名校验先于建目录


def test_save_creates_missing_dir(tmp_path, monkeypatch):
    target = tmp_path / "nested" / "tracks"
    monkeypatch.setattr(track_store, "uploads_dir", target)
    assert not target.exists()
    key = track_store.save_track(b"<gpx/>")
    assert target.is_dir()
    assert (target / key.removeprefix("tracks/")).exists()


def test_read_rejects_invalid_keys(tmp_tracks_dir):
    bad_keys = [
        "../x.gpx",
        "tracks/../../etc/passwd",
        "任意串",
        "",
        "tracks/notahexvalue.gpx",
        "tracks/0123456789abcdef0123456789abcdef.txt",
        "tracks/0123456789abcdef0123456789abcdef.exe",
        "other/0123456789abcdef0123456789abcdef.gpx",
        "tracks/0123456789ABCDEF0123456789ABCDEF.gpx",
        "tracks/0123456789abcdef0123456789abcdef.GPX",
        "tracks/0123456789abcdef0123456789abcdefg.gpx",
        "tracks/0123456789abcdef0123456789abcdef.gpx\n",
        "tracks/0123456789abcdef0123456789abcdef.gpx/../../x",
    ]
    for key in bad_keys:
        with pytest.raises(ValueError):
            track_store.read_track_bytes(key)
        with pytest.raises(ValueError):
            track_store.read_track_text(key)
