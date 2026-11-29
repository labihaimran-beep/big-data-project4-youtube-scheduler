import pytest
from app.config import load_config
from app.storage import R2Storage, StorageError
from app.youtube import LiveYouTube, YouTubeError
from tests import fakeservers as F


@pytest.fixture
def g(tmp_path):
    srv, base, state = F.google()
    cfg = load_config({"DATA_DIR": str(tmp_path), "GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "sec", "GOOGLE_TOKEN_URL": base + "/token", "GOOGLE_REVOKE_URL": base + "/revoke",
                       "YT_API_BASE": base, "YT_CHUNK_BYTES": 1000, "YT_RETRY_SLEEP": 0})
    yield LiveYouTube(cfg, sleep=lambda s: None), state, tmp_path
    srv.shutdown()


def vid(tmp_path, n=3500):
    p = tmp_path / "v.mp4"; p.write_bytes(bytes(i % 251 for i in range(n))); return p


def test_auth_url_has_required_oauth_parameters(g):
    from urllib.parse import urlparse, parse_qs
    q = parse_qs(urlparse(g[0].auth_url("STATE1")).query)
    assert q["state"] == ["STATE1"] and q["access_type"] == ["offline"] and q["prompt"] == ["consent"] and q["response_type"] == ["code"]
    assert "youtube.upload" in q["scope"][0] and q["client_id"] == ["cid"]


def test_code_exchange_refresh_and_errors(g):
    yt = g[0]
    assert yt.exchange_code("good")["refresh_token"] == "RT" and yt.refresh("RT")["access_token"] == "AT-new"
    with pytest.raises(YouTubeError, match="refresh token") as e: yt.exchange_code("norefresh")
    with pytest.raises(YouTubeError) as e: yt.exchange_code("junk")
    assert e.value.kind == "auth"
    with pytest.raises(YouTubeError) as e: yt.refresh("revoked")
    assert e.value.kind == "auth"


def test_channel_info_ok_unauthorised_and_no_channel(g):
    yt, st, _ = g
    assert yt.channel_info("AT") == {"id": "UC9", "title": "Shop"}
    with pytest.raises(YouTubeError) as e: yt.channel_info("old")
    assert e.value.kind == "auth"
    st["channels"] = []
    with pytest.raises(YouTubeError, match="no YouTube channel"): yt.channel_info("AT")


def test_chunked_resumable_upload_sends_exact_bytes_and_metadata(g):
    yt, st, tmp = g; p = vid(tmp)
    out = yt.upload_video("AT", p, {"title": "T", "description": "D", "tags": ["a", "b"], "privacy": "unlisted", "made_for_kids": False})
    assert out == "YTID123" and st["received"] == p.read_bytes() and st["puts"] == 4          # 3500 bytes / 1000-byte chunks
    assert st["auth"] == "Bearer AT" and st["init"]["snippet"]["title"] == "T" and st["init"]["snippet"]["tags"] == ["a", "b"]
    assert st["init"]["status"] == {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False}


def test_upload_resumes_after_server_error_without_duplicating_bytes(g):
    yt, st, tmp = g; p = vid(tmp)
    st["put_script"] = [None, 503, 503]                      # chunk1 ok, chunk2 fails twice, then continues
    assert yt.upload_video("AT", p, {"title": "T"}) == "YTID123" and st["received"] == p.read_bytes()
    assert ("PUT", "bytes */3500") in st["log"]              # asked the server where it was


def test_upload_gives_up_after_repeated_failures_as_transient(g):
    yt, st, tmp = g
    st["put_script"] = [503] * 20
    with pytest.raises(YouTubeError) as e: yt.upload_video("AT", vid(tmp), {"title": "T"})
    assert e.value.kind == "transient"


@pytest.mark.parametrize("status,reason,kind", [(403, "quotaExceeded", "quota"), (401, "authError", "auth"), (400, "invalidTitle", "permanent"), (500, "", "transient"), (403, "uploadLimitExceeded", "quota")])
def test_error_classification_at_upload_start(g, status, reason, kind):
    yt, st, tmp = g; st["init_status"], st["init_reason"] = status, reason
    with pytest.raises(YouTubeError) as e: yt.upload_video("AT", vid(tmp), {"title": "T"})
    assert e.value.kind == kind


def test_thumbnail_upload_and_failure(g):
    yt, st, tmp = g; p = tmp / "t.png"; p.write_bytes(b"\x89PNG" * 50)
    yt.set_thumbnail("AT", "V1", p, "image/png"); assert st["thumb"] == ("V1", 200)
    st["thumb_status"] = 403
    with pytest.raises(YouTubeError): yt.set_thumbnail("AT", "V1", p, "image/png")


def test_network_down_is_transient(tmp_path):
    cfg = load_config({"DATA_DIR": str(tmp_path), "GOOGLE_CLIENT_ID": "c", "GOOGLE_CLIENT_SECRET": "s", "GOOGLE_TOKEN_URL": "http://127.0.0.1:9/token"})
    with pytest.raises(YouTubeError) as e: LiveYouTube(cfg).refresh("x")
    assert e.value.kind == "transient"


def test_missing_client_credentials_rejected(tmp_path):
    with pytest.raises(YouTubeError): LiveYouTube(load_config({"DATA_DIR": str(tmp_path)}))


# ------------------------------------------------------------------ R2 -----
def test_r2_roundtrip_against_fake_s3(tmp_path):
    srv, base, st = F.s3()
    try:
        r2 = R2Storage("", "AK", "SK", "bucket", endpoint=base)
        src = tmp_path / "a.bin"; src.write_bytes(b"hello video" * 1000)
        r2.save("u1/videos/a.mp4", src, "video/mp4")
        assert st["objects"]["/bucket/u1/videos/a.mp4"] == (src.read_bytes(), "video/mp4") and r2.exists("u1/videos/a.mp4")
        dest = tmp_path / "b.bin"; r2.download("u1/videos/a.mp4", dest); assert dest.read_bytes() == src.read_bytes()
        assert "X-Amz-Signature=" in r2.presigned_url("u1/videos/a.mp4", 600, "a.mp4", "video/mp4")
        r2.delete("u1/videos/a.mp4"); assert not r2.exists("u1/videos/a.mp4")
        with pytest.raises(StorageError): r2.download("missing", tmp_path / "c")
    finally:
        srv.shutdown()


def test_r2_rejects_unsigned_and_missing_config(tmp_path):
    with pytest.raises(StorageError): R2Storage("", "", "", "")
    srv, base, st = F.s3()
    try:
        bad = R2Storage("", "WRONG", "SK", "bucket", endpoint=base)
        src = tmp_path / "a"; src.write_bytes(b"x")
        with pytest.raises(StorageError, match="403"): bad.save("k", src, "x/y")
    finally:
        srv.shutdown()
