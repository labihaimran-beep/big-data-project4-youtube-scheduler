import hashlib, os
from datetime import datetime, timezone
import pytest
from app import security, validators as V, db
from app.storage import presign_url, sign_headers, LocalStorage, StorageError


def test_sigv4_matches_aws_documentation_example():
    u = presign_url("GET", "examplebucket.s3.amazonaws.com", "/test.txt", "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "us-east-1", 86400,
                    datetime(2013, 5, 24, tzinfo=timezone.utc))
    assert u.endswith("X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404")


def test_sigv4_header_signing_shape_and_determinism():
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    a = sign_headers("PUT", "h.example", "/b/k", "AK", "SK", "auto", now, extra={"Content-Type": "video/mp4"})
    assert a == sign_headers("PUT", "h.example", "/b/k", "AK", "SK", "auto", now, extra={"Content-Type": "video/mp4"})
    assert "Credential=AK/20260102/auto/s3/aws4_request" in a["authorization"] and "content-type" in a["authorization"] and "host" not in a
    assert a != sign_headers("PUT", "h.example", "/b/k2", "AK", "SK", "auto", now, extra={"Content-Type": "video/mp4"})


def test_local_storage_blocks_path_traversal(tmp_path):
    s = LocalStorage(tmp_path / "root")
    src = tmp_path / "a"; src.write_bytes(b"x")
    s.save("u1/videos/a.mp4", src, "video/mp4"); assert s.exists("u1/videos/a.mp4")
    with pytest.raises(StorageError): s.save("../evil", src, "x")
    s.delete("u1/videos/a.mp4"); assert not s.exists("u1/videos/a.mp4")


def test_token_cipher_roundtrip_and_wrong_key():
    from cryptography.fernet import Fernet
    k = Fernet.generate_key(); c = security.TokenCipher(k); blob = c.encrypt("refresh-secret")
    assert "refresh-secret" not in blob and c.decrypt(blob) == "refresh-secret"
    with pytest.raises(ValueError): security.TokenCipher(Fernet.generate_key()).decrypt(blob)


def test_password_rules_and_hash():
    assert security.password_problem("short1") and security.password_problem("onlyletterslong") and security.password_problem("goodpass123") is None
    h = security.hash_password("goodpass123"); assert h != "goodpass123" and security.verify_password(h, "goodpass123") and not security.verify_password(h, "x")


def test_safe_next_blocks_open_redirects():
    assert security.safe_next("/dashboard") == "/dashboard"
    for bad in ("http://evil.com", "//evil.com", "javascript:alert(1)", "evil", None):
        assert security.safe_next(bad) is None


def test_login_throttle():
    t = security.LoginThrottle(limit=3, window=60)
    for _ in range(3): t.fail("k")
    assert t.blocked("k") and not t.blocked("other"); t.reset("k"); assert not t.blocked("k")


def test_sniff(tmp_path):
    cases = {b"\xff\xd8\xff\xe0abc" + b"0" * 20: "image/jpeg", b"\x89PNG\r\n\x1a\n" + b"0" * 20: "image/png", b"RIFF\x00\x00\x00\x00WEBPVP8 ": "image/webp",
             b"\x00\x00\x00\x18ftypmp42" + b"0" * 8: "video/mp4", b"\x00\x00\x00\x14ftypqt  " + b"0" * 8: "video/quicktime", b"\x1a\x45\xdf\xa3" + b"0" * 20: "video/webm",
             b"MZ\x90\x00 an exe": None, b"<html>": None, b"": None}
    for i, (data, want) in enumerate(cases.items()):
        p = tmp_path / f"f{i}"; p.write_bytes(data); assert V.sniff(p) == want


def test_post_field_validation():
    ok = V.validate_post_fields({"title": " Hi ", "description": "d", "tags": "a, b ,,c", "visibility": "public"})
    assert ok["title"] == "Hi" and ok["tags"] == "a, b, c" and ok["visibility"] == "public"
    for bad in ({"title": ""}, {"title": "x" * 101}, {"title": "a<b"}, {"title": "t", "description": "x>y"}, {"title": "t", "visibility": "secret"},
                {"title": "t", "tags": ",".join("x" * 60 for _ in range(10))}, {"title": "t", "description": "é" * 3000}):
        with pytest.raises(ValueError): V.validate_post_fields(bad)


def test_local_to_utc_conversions_and_dst_gap():
    assert V.local_to_utc("2026-12-01", "18:30", "Asia/Karachi") == datetime(2026, 12, 1, 13, 30, tzinfo=timezone.utc)
    assert V.local_to_utc("2026-07-01", "12:00", "America/New_York").hour == 16                     # EDT = UTC-4
    with pytest.raises(ValueError, match="does not exist"): V.local_to_utc("2026-03-08", "02:30", "America/New_York")
    with pytest.raises(ValueError): V.local_to_utc("nope", "12:00", "UTC")
    assert V.valid_tz("Europe/London") and not V.valid_tz("Mars/Base")


def test_db_iso_roundtrip():
    n = db.now_utc(); assert db.parse_iso(db.iso(n)) == n
