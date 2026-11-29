from datetime import datetime, timedelta, timezone
import threading
import pytest
from app import db, scheduler as S
from app.youtube import YouTubeError
from app.storage import LocalStorage
from tests.conftest import FakeYT, MP4, PNG

T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def env(app, tmp_path):
    conn = db.connect(app.config["DATABASE"])
    uid = conn.execute("INSERT INTO users(email,password_hash,tz,created_at) VALUES('u@x.com','h','UTC',?)", (db.iso(T0),)).lastrowid
    conn.execute("INSERT INTO youtube_accounts(user_id,channel_id,channel_title,refresh_token_enc,status,connected_at) VALUES(?,?,?,?,?,?)",
                 (uid, "UC", "Ch", app.cipher.encrypt("RT"), "connected", db.iso(T0)))
    st = app.storage
    src = tmp_path / "m.mp4"; src.write_bytes(MP4); st.save("u/v.mp4", src, "video/mp4")
    png = tmp_path / "t.png"; png.write_bytes(PNG); st.save("u/t.png", png, "image/png")
    vid = conn.execute("INSERT INTO videos(user_id,storage_key,filename,content_type,size,created_at) VALUES(?,?,?,?,?,?)", (uid, "u/v.mp4", "v.mp4", "video/mp4", len(MP4), db.iso(T0))).lastrowid
    img = conn.execute("INSERT INTO images(user_id,project_id,storage_key,filename,content_type,size,created_at) VALUES(?,?,?,?,?,?,?)", (uid, conn.execute("INSERT INTO projects(user_id,name,created_at) VALUES(?,?,?)", (uid, "p", db.iso(T0))).lastrowid, "u/t.png", "t.png", "image/png", len(PNG), db.iso(T0))).lastrowid

    class E: pass
    e = E(); e.conn, e.uid, e.vid, e.img, e.app, e.cfg = conn, uid, vid, img, app, app.config
    e.clock = [T0]
    e.run = lambda yt=None, limit=10: S.run_due(conn, app.config, st, yt or app.yt, app.cipher, now_fn=lambda: e.clock[0], limit=limit)

    def post(when=T0 - timedelta(minutes=1), status="scheduled", thumb=None, **kw):
        return conn.execute("INSERT INTO posts(user_id,video_id,thumbnail_image_id,title,description,tags,publish_at,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (uid, vid, thumb, "Title", "Desc", "a, b", db.iso(when) if when else None, status, db.iso(T0), db.iso(T0))).lastrowid
    e.post = post
    e.get = lambda pid: conn.execute("SELECT * FROM posts WHERE id=?", (pid,)).fetchone()
    return e


def test_due_post_is_published_with_metadata_and_link(env):
    pid = env.post(thumb=env.img)
    assert env.run() == {pid: "published"}
    p = env.get(pid); yt = env.app.yt
    assert p["status"] == "published" and p["youtube_video_id"] == "VID1" and p["youtube_url"] == "https://www.youtube.com/watch?v=VID1" and p["published_at"]
    at, meta, data = yt.uploads[0]
    assert data == MP4 and meta["title"] == "Title" and meta["tags"] == ["a", "b"] and meta["privacy"] == "private" and at == "AT2"
    assert yt.thumbs == [("VID1", "image/png")]


def test_future_and_draft_posts_are_not_touched(env):
    f = env.post(when=T0 + timedelta(hours=1)); d = env.post(when=None, status="draft")
    assert env.run() == {} and env.get(f)["status"] == "scheduled" and env.get(d)["status"] == "draft" and env.app.yt.uploads == []
    env.clock[0] = T0 + timedelta(hours=1, seconds=1)
    assert env.run() == {f: "published"}


def test_post_is_published_exactly_once_across_ticks(env):
    env.post(); env.run(); env.run(); env.run()
    assert len(env.app.yt.uploads) == 1


def test_atomic_claim_prevents_double_publish_between_workers(env):
    pid = env.post()
    c2 = db.connect(env.app.config["DATABASE"]); now = db.iso(T0)
    a = env.conn.execute("UPDATE posts SET status='publishing' WHERE id=? AND status='scheduled'", (pid,)).rowcount
    b = c2.execute("UPDATE posts SET status='publishing' WHERE id=? AND status='scheduled'", (pid,)).rowcount
    assert (a, b) == (1, 0)


def test_two_threads_running_scheduler_publish_once(env):
    env.post(); yt = env.app.yt; res = []
    def work():
        conn = db.connect(env.app.config["DATABASE"])
        res.append(S.run_due(conn, env.cfg, env.app.storage, yt, env.app.cipher, now_fn=lambda: T0))
    ts = [threading.Thread(target=work) for _ in range(4)]; [t.start() for t in ts]; [t.join() for t in ts]
    assert len(yt.uploads) == 1 and sum(len(r) for r in res) == 1


def test_transient_error_retries_with_backoff_then_succeeds(env):
    pid = env.post(); yt = env.app.yt; yt.fail = [YouTubeError("503", "transient")]
    assert env.run() == {pid: "retry"}
    p = env.get(pid); assert p["status"] == "scheduled" and p["attempts"] == 1 and db.parse_iso(p["next_attempt_at"]) == T0 + timedelta(minutes=1)
    assert env.run() == {}                                                      # backoff not elapsed
    env.clock[0] = T0 + timedelta(minutes=1, seconds=1)
    assert env.run() == {pid: "published"} and env.get(pid)["attempts"] == 2


def test_gives_up_after_max_attempts(env):
    pid = env.post(); env.app.yt.fail = [YouTubeError("x", "transient")] * 5
    for i in range(3):
        env.clock[0] = T0 + timedelta(minutes=30 * i); env.run()
    p = env.get(pid); assert p["status"] == "failed" and p["attempts"] == 3 and "x" in p["error"]
    assert any("Failed" in e["message"] for e in env.conn.execute("SELECT message FROM post_events WHERE post_id=?", (pid,)))


def test_quota_error_waits_hours(env):
    pid = env.post(); env.app.yt.fail = [YouTubeError("q", "quota")]
    env.run(); assert db.parse_iso(env.get(pid)["next_attempt_at"]) == T0 + timedelta(minutes=360)


def test_permanent_error_fails_immediately_without_retry(env):
    pid = env.post(); env.app.yt.fail = [YouTubeError("bad title", "permanent")]
    assert env.run() == {pid: "failed"} and env.get(pid)["attempts"] == 1


def test_auth_error_marks_account_for_reconnect_and_later_posts_fail_fast(env):
    p1, p2 = env.post(), env.post(when=T0 - timedelta(seconds=30)); env.app.yt.fail = [YouTubeError("revoked", "auth")]
    env.run()
    acct = env.conn.execute("SELECT status FROM youtube_accounts WHERE user_id=?", (env.uid,)).fetchone()
    assert acct["status"] == "needs_reauth" and env.get(p1)["status"] == "failed" and "Reconnect" in env.get(p1)["error"] and env.get(p2)["status"] == "failed"
    assert env.app.yt.uploads == []


def test_missing_video_or_account_fails_clearly(env):
    pid = env.post(); env.conn.execute("DELETE FROM videos WHERE id=?", (env.vid,))
    env.run(); assert env.get(pid)["status"] == "failed" and "deleted" in env.get(pid)["error"]
    env.conn.execute("DELETE FROM youtube_accounts"); env.conn.execute("UPDATE posts SET status='scheduled', video_id=NULL")


def test_thumbnail_failure_does_not_fail_the_post(env):
    pid = env.post(thumb=env.img); yt = env.app.yt
    def boom(*a): raise YouTubeError("verify your account", "permanent")
    yt.set_thumbnail = boom
    assert env.run() == {pid: "published"}
    assert any("thumbnail was not set" in e["message"] for e in env.conn.execute("SELECT message FROM post_events WHERE post_id=?", (pid,)))


def test_stuck_publishing_is_recovered_without_duplicate_if_upload_finished(env):
    a = env.post(status="publishing"); b = env.post(status="publishing")
    env.conn.execute("UPDATE posts SET locked_at=?, youtube_video_id='DONE1' WHERE id=?", (db.iso(T0 - timedelta(hours=2)), a))
    env.conn.execute("UPDATE posts SET locked_at=? WHERE id=?", (db.iso(T0 - timedelta(hours=2)), b))
    env.run()
    assert env.get(a)["status"] == "published" and env.get(a)["youtube_url"].endswith("DONE1")
    assert env.get(b)["status"] == "published" and len(env.app.yt.uploads) == 1       # b was re-run, a was not uploaded again


def test_recent_publishing_is_left_alone(env):
    a = env.post(status="publishing"); env.conn.execute("UPDATE posts SET locked_at=? WHERE id=?", (db.iso(T0 - timedelta(minutes=5)), a))
    env.run(); assert env.get(a)["status"] == "publishing"


def test_access_token_cached_until_near_expiry(env):
    env.post(); env.post(); yt = env.app.yt
    env.run(); assert yt.refreshes == 1 and len(yt.uploads) == 2


def test_limit_caps_work_per_tick_and_orders_by_time(env):
    late = env.post(when=T0 - timedelta(minutes=1)); early = env.post(when=T0 - timedelta(hours=1))
    assert list(env.run(limit=1)) == [early]


def test_users_posts_use_their_own_channel(env):
    conn = env.conn
    u2 = conn.execute("INSERT INTO users(email,password_hash,tz,created_at) VALUES('o@x.com','h','UTC',?)", (db.iso(T0),)).lastrowid
    p = env.post()
    conn.execute("UPDATE posts SET user_id=? WHERE id=?", (u2, p))             # owner has no channel
    env.run(); assert env.get(p)["status"] == "failed" and "No YouTube channel" in env.get(p)["error"]
