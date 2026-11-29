import io, re
from datetime import datetime, timedelta, timezone
import pytest
from app import db
from tests.conftest import Client, make_project, upload_video, upload_image, MP4, JPG, PNG


def dbq(app, sql, *a):
    c = db.connect(app.config["DATABASE"]); r = c.execute(sql, a).fetchall(); c.close(); return r


def future(days=2, hour=18):
    d = datetime.now(timezone.utc) + timedelta(days=days)
    return d.strftime("%Y-%m-%d"), f"{hour:02d}:30"


def new_video(user, with_project=True):
    pid = make_project(user) if with_project else None
    upload_video(user, pid)
    return pid, dbq(user.app, "SELECT id FROM videos ORDER BY id DESC LIMIT 1")[0]["id"]


def schedule(user, vid, **over):
    d, t = future()
    data = {"title": "Summer lawn", "description": "Soft", "tags": "lawn, summer", "visibility": "public", "date": d, "time": t, "action": "schedule"}
    data.update(over)
    return user.post(f"/posts/new/{vid}", data, page=f"/posts/new/{vid}")


# ---------------------------------------------------------------- auth ------
def test_register_login_logout_flow(app):
    c = Client(app)
    assert c.get("/dashboard").status_code == 302
    assert c.register().status_code == 302 and c.get("/dashboard").status_code == 200
    c.post("/logout"); assert c.get("/dashboard").status_code == 302
    r = c.c.post("/login", data={"csrf_token": c.token("/login"), "email": "a@example.com", "password": "correct horse 9"}); assert r.status_code == 302


@pytest.mark.parametrize("email,pw,pw2", [("bad", "correct horse 9", "correct horse 9"), ("x@y.com", "short1", "short1"), ("x@y.com", "correct horse 9", "different 99")])
def test_register_validation(app, email, pw, pw2):
    c = Client(app)
    r = c.c.post("/register", data={"csrf_token": c.token("/register"), "email": email, "password": pw, "password2": pw2, "tz": "UTC"})
    assert r.status_code == 400 and dbq(app, "SELECT COUNT(*) n FROM users")[0]["n"] == 0


def test_duplicate_email_and_password_is_hashed(app, user):
    assert Client(app).register().status_code == 400
    assert "correct horse" not in dbq(app, "SELECT password_hash h FROM users")[0]["h"]


def test_wrong_password_and_lockout(app, user):
    c = Client(app)
    for i in range(5):
        r = c.c.post("/login", data={"csrf_token": c.token("/login"), "email": "a@example.com", "password": "nope"}); assert r.status_code == 401
    r = c.c.post("/login", data={"csrf_token": c.token("/login"), "email": "a@example.com", "password": "correct horse 9"}); assert r.status_code == 429


def test_login_redirect_target_is_same_site_only(app, user):
    c = Client(app)
    r = c.c.post("/login?next=//evil.com", data={"csrf_token": c.token("/login"), "email": "a@example.com", "password": "correct horse 9"})
    assert r.headers["Location"].endswith("/dashboard")


def test_csrf_required_on_every_post(app, user):
    assert user.c.post("/projects", data={"name": "x"}).status_code == 400
    assert user.c.post("/projects", data={"name": "x", "csrf_token": "forged"}).status_code == 400
    assert user.c.post("/logout").status_code == 400


def test_security_headers(app, user):
    r = user.get("/dashboard")
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["X-Content-Type-Options"] == "nosniff" and "default-src 'self'" in r.headers["Content-Security-Policy"]


# ------------------------------------------------------------ content -------
def test_project_create_edit_and_validation(app, user):
    pid = make_project(user)
    assert user.post(f"/projects/{pid}", {"name": "Renamed", "product_name": "P", "description": "", "default_tags": ""}, page=f"/projects/{pid}").status_code == 302
    assert dbq(app, "SELECT name FROM projects")[0]["name"] == "Renamed"
    r = user.post("/projects", {"name": ""}, page="/projects", follow_redirects=True); assert "required" in r.get_data(as_text=True)


def test_image_upload_validation_and_limit(app, user):
    pid = make_project(user)
    upload_image(user, pid); assert len(dbq(app, "SELECT id FROM images")) == 1
    r = upload_image(user, pid, data=b"MZ not an image", name="evil.jpg"); assert len(dbq(app, "SELECT id FROM images")) == 1          # extension is not trusted
    r = user.get(f"/projects/{pid}"); assert "front" in r.get_data(as_text=True)
    upload_image(user, pid, data=JPG + b"0" * (1024 * 1024 + 10)); assert len(dbq(app, "SELECT id FROM images")) == 1                 # over MAX_IMAGE_MB
    app.config["MAX_IMAGES_PER_PROJECT"] = 2; upload_image(user, pid); upload_image(user, pid); assert len(dbq(app, "SELECT id FROM images")) == 2


def test_video_upload_validation(app, user):
    assert upload_video(user).status_code == 302 and len(dbq(app, "SELECT id FROM videos")) == 1
    upload_video(user, data=b"MZ" + b"0" * 100, name="x.mp4"); upload_video(user, data=b"")
    upload_video(user, data=MP4 + b"0" * (2 * 1024 * 1024))
    assert len(dbq(app, "SELECT id FROM videos")) == 1
    key = dbq(app, "SELECT storage_key k FROM videos")[0]["k"]; assert app.storage.exists(key) and key.startswith("u1/videos/")


def test_media_served_with_range_support_and_correct_type(app, user):
    _, vid = new_video(user)
    r = user.get(f"/media/video/{vid}"); assert r.status_code == 200 and r.mimetype == "video/mp4" and r.data == MP4
    r = user.c.get(f"/media/video/{vid}", headers={"Range": "bytes=0-9"}); assert r.status_code == 206 and len(r.data) == 10


def test_video_delete_blocked_while_post_active_then_allowed(app, user):
    _, vid = new_video(user); schedule(user, vid)
    r = user.post(f"/videos/{vid}/delete", page=f"/videos/{vid}", follow_redirects=True); assert "used by a draft or scheduled" in r.get_data(as_text=True)
    pid = dbq(app, "SELECT id FROM posts")[0]["id"]; user.post(f"/posts/{pid}/delete", page=f"/posts/{pid}")
    key = dbq(app, "SELECT storage_key k FROM videos")[0]["k"]
    user.post(f"/videos/{vid}/delete", page=f"/videos/{vid}"); assert not dbq(app, "SELECT * FROM videos") and not app.storage.exists(key)


def test_project_delete_removes_files(app, user):
    pid, vid = new_video(user); upload_image(user, pid)
    keys = [r["k"] for r in dbq(app, "SELECT storage_key k FROM images UNION SELECT storage_key FROM videos")]
    user.post(f"/projects/{pid}/delete", page=f"/projects/{pid}")
    assert not dbq(app, "SELECT * FROM projects") and not any(app.storage.exists(k) for k in keys)


# ------------------------------------------------------------ isolation -----
def test_users_cannot_see_or_change_each_others_data(app, user, user2):
    pid, vid = new_video(user); upload_image(user, pid); schedule(user, vid)
    post_id, img = dbq(app, "SELECT id FROM posts")[0]["id"], dbq(app, "SELECT id FROM images")[0]["id"]
    for path in (f"/projects/{pid}", f"/videos/{vid}", f"/posts/{post_id}", f"/posts/{post_id}/edit", f"/media/video/{vid}", f"/media/image/{img}", f"/posts/new/{vid}"):
        assert user2.get(path).status_code == 404, path
    for path in (f"/projects/{pid}/delete", f"/videos/{vid}/delete", f"/posts/{post_id}/delete", f"/posts/{post_id}/unschedule", f"/posts/{post_id}/publish-now", f"/images/{img}/delete", f"/projects/{pid}/images"):
        assert user2.post(path, {}, page="/projects").status_code == 404, path
    assert user2.post(f"/projects/{pid}", {"name": "hacked"}, page="/projects").status_code == 404
    assert dbq(app, "SELECT name FROM projects")[0]["name"] == "Lawn Suit" and len(dbq(app, "SELECT id FROM posts")) == 1
    assert "Summer lawn" not in user2.get("/dashboard").get_data(as_text=True)


def test_cannot_attach_someone_elses_thumbnail_or_video_to_a_post(app, user, user2):
    pid, vid = new_video(user); upload_image(user, pid, data=PNG, name="a.png"); img = dbq(app, "SELECT id FROM images")[0]["id"]
    pid2, vid2 = new_video(user2)
    r = schedule(user2, vid2, thumbnail_image_id=str(img)); assert r.status_code == 400 and not dbq(app, "SELECT * FROM posts")
    assert schedule(user2, vid).status_code == 404


# ---------------------------------------------------------- scheduling ------
def test_schedule_converts_local_time_to_utc(app, user):
    _, vid = new_video(user); d, t = future(3, 20)
    schedule(user, vid, date=d, time="20:30")
    p = dbq(app, "SELECT * FROM posts")[0]
    want = datetime.strptime(f"{d} 20:30", "%Y-%m-%d %H:%M") - timedelta(hours=5)                 # Asia/Karachi = UTC+5
    assert p["status"] == "scheduled" and p["publish_at"] == want.strftime("%Y-%m-%dT%H:%M:%SZ") and p["visibility"] == "public"
    assert dbq(app, "SELECT COUNT(*) n FROM post_events")[0]["n"] == 1


def test_schedule_rejects_past_and_bad_input(app, user):
    _, vid = new_video(user)
    y = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    assert schedule(user, vid, date=y).status_code == 400
    for bad in ({"title": ""}, {"date": ""}, {"visibility": "x"}, {"title": "<script>"}, {"title": "x" * 101}):
        assert schedule(user, vid, **bad).status_code == 400
    assert not dbq(app, "SELECT * FROM posts")


def test_save_draft_needs_no_time(app, user):
    _, vid = new_video(user)
    r = schedule(user, vid, action="draft", date="", time=""); assert r.status_code == 302
    p = dbq(app, "SELECT * FROM posts")[0]; assert p["status"] == "draft" and p["publish_at"] is None


def test_edit_reschedule_unschedule_delete(app, user):
    _, vid = new_video(user); schedule(user, vid); pid = dbq(app, "SELECT id FROM posts")[0]["id"]
    d, _ = future(5)
    r = user.post(f"/posts/{pid}/edit", {"title": "New title", "description": "", "tags": "", "visibility": "unlisted", "date": d, "time": "09:15", "action": "schedule"}, page=f"/posts/{pid}/edit")
    p = dbq(app, "SELECT * FROM posts")[0]; assert r.status_code == 302 and p["title"] == "New title" and p["publish_at"].endswith("T04:15:00Z") and p["visibility"] == "unlisted"
    assert "09:15" in user.get(f"/posts/{pid}/edit").get_data(as_text=True)                       # form is pre-filled in the user's time zone
    user.post(f"/posts/{pid}/unschedule", page=f"/posts/{pid}"); assert dbq(app, "SELECT status s, publish_at a FROM posts")[0]["s"] == "draft"
    user.post(f"/posts/{pid}/delete", page="/dashboard"); assert not dbq(app, "SELECT * FROM posts")


def test_published_and_publishing_posts_cannot_be_edited(app, user):
    _, vid = new_video(user); schedule(user, vid); pid = dbq(app, "SELECT id FROM posts")[0]["id"]
    for st in ("published", "publishing"):
        c = db.connect(app.config["DATABASE"]); c.execute("UPDATE posts SET status=? WHERE id=?", (st, pid)); c.close()
        assert user.get(f"/posts/{pid}/edit").status_code == 302
        r = user.post(f"/posts/{pid}/edit", {"title": "hack", "action": "draft"}, page=f"/posts/{pid}"); assert dbq(app, "SELECT title FROM posts")[0]["title"] == "Summer lawn"
        user.post(f"/posts/{pid}/unschedule", page=f"/posts/{pid}"); assert dbq(app, "SELECT status s FROM posts")[0]["s"] == st


def test_publish_now_needs_channel_then_queues_then_scheduler_publishes(app, user):
    _, vid = new_video(user); schedule(user, vid); pid = dbq(app, "SELECT id FROM posts")[0]["id"]
    user.post(f"/posts/{pid}/publish-now", page=f"/posts/{pid}"); assert dbq(app, "SELECT publish_at a FROM posts")[0]["a"] > db.iso(datetime.now(timezone.utc) + timedelta(hours=1))
    user.get("/youtube/connect") if False else None
    user.c.get("/youtube/callback?state=bad")
    # connect through the (fake) OAuth flow
    r = user.get("/youtube/connect"); state = re.search(r"state=([\w-]+)", r.headers["Location"]).group(1)
    assert user.get(f"/youtube/callback?state={state}&code=good").status_code == 302
    user.post(f"/posts/{pid}/publish-now", page=f"/posts/{pid}")
    from app import scheduler as S
    c = db.connect(app.config["DATABASE"]); out = S.run_due(c, app.config, app.storage, app.yt, app.cipher); c.close()
    assert out == {pid: "published"}
    page = user.get("/dashboard").get_data(as_text=True)
    assert "youtube.com/watch?v=VID1" in page and "published" in page


def test_retry_only_for_failed(app, user):
    _, vid = new_video(user); schedule(user, vid); pid = dbq(app, "SELECT id FROM posts")[0]["id"]
    user.post(f"/posts/{pid}/retry", page=f"/posts/{pid}"); assert dbq(app, "SELECT status s FROM posts")[0]["s"] == "scheduled" and dbq(app, "SELECT publish_at a FROM posts")[0]["a"] > db.iso(datetime.now(timezone.utc) + timedelta(hours=1))
    c = db.connect(app.config["DATABASE"]); c.execute("UPDATE posts SET status='failed', error='boom'"); c.close()
    assert "boom" in user.get("/dashboard").get_data(as_text=True)
    user.post(f"/posts/{pid}/retry", page=f"/posts/{pid}"); assert dbq(app, "SELECT status s, error e FROM posts")[0]["e"] is None


def test_daily_quota_warning(app, user):
    _, vid = new_video(user); app.config["YT_DAILY_UPLOAD_WARNING"] = 2
    schedule(user, vid); r = schedule(user, vid, title="two")
    assert "uploads scheduled" in user.get("/dashboard").get_data(as_text=True) or "uploads scheduled" in user.get(r.headers["Location"]).get_data(as_text=True)


def test_dashboard_counts_and_filter(app, user):
    _, vid = new_video(user)
    schedule(user, vid); schedule(user, vid, action="draft", date="", time="", title="Draft one"); schedule(user, vid, title="Second")
    c = db.connect(app.config["DATABASE"]); c.execute("UPDATE posts SET status='failed' WHERE title='Second'"); c.execute("INSERT INTO posts(user_id,video_id,title,status,created_at,updated_at,youtube_url) VALUES(1,?,?,?,?,?,?)", (vid, "Done", "published", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "https://www.youtube.com/watch?v=Z")); c.close()
    h = user.get("/dashboard").get_data(as_text=True)
    nums = re.findall(r"<b>(\d+)</b><span>([^<]+)</span>", h); assert nums == [("1", "Scheduled"), ("1", "Pending (drafts, in progress)"), ("1", "Successful"), ("1", "Failed")]
    f = user.get("/dashboard?status=failed").get_data(as_text=True); assert "Second" in f and "Draft one" not in f


# ------------------------------------------------------------- YouTube ------
def test_oauth_state_is_verified(app, user):
    r = user.get("/youtube/connect"); assert "accounts.example/auth" in r.headers["Location"]
    state = re.search(r"state=([\w-]+)", r.headers["Location"]).group(1)
    user.get("/youtube/callback?state=WRONG&code=good"); assert not dbq(app, "SELECT * FROM youtube_accounts")
    user.get("/youtube/callback?state=" + state + "&code=good"); assert not dbq(app, "SELECT * FROM youtube_accounts")             # state is single-use and was consumed
    r = user.get("/youtube/connect"); state = re.search(r"state=([\w-]+)", r.headers["Location"]).group(1)
    user.get(f"/youtube/callback?state={state}&code=good"); a = dbq(app, "SELECT * FROM youtube_accounts")[0]
    assert a["channel_title"] == "My Channel" and a["status"] == "connected"


def test_tokens_are_stored_encrypted(app, user):
    r = user.get("/youtube/connect"); state = re.search(r"state=([\w-]+)", r.headers["Location"]).group(1); user.get(f"/youtube/callback?state={state}&code=good")
    a = dbq(app, "SELECT * FROM youtube_accounts")[0]
    assert "RT" != a["refresh_token_enc"] and app.cipher.decrypt(a["refresh_token_enc"]) == "RT" and app.cipher.decrypt(a["access_token_enc"]) == "AT"
    assert "RT" not in user.get("/youtube").get_data(as_text=True)


def test_oauth_denied_or_failed_shows_message(app, user):
    r = user.get("/youtube/connect"); state = re.search(r"state=([\w-]+)", r.headers["Location"]).group(1)
    assert "cancelled or denied" in user.get("/youtube/callback?error=access_denied", follow_redirects=True).get_data(as_text=True)
    r = user.get("/youtube/connect"); state = re.search(r"state=([\w-]+)", r.headers["Location"]).group(1)
    assert "bad code" in user.get(f"/youtube/callback?state={state}&code=bad", follow_redirects=True).get_data(as_text=True)


def test_disconnect_deletes_token_revokes_and_unschedules(app, user):
    _, vid = new_video(user); schedule(user, vid)
    r = user.get("/youtube/connect"); state = re.search(r"state=([\w-]+)", r.headers["Location"]).group(1); user.get(f"/youtube/callback?state={state}&code=good")
    user.post("/youtube/disconnect", page="/youtube")
    assert not dbq(app, "SELECT * FROM youtube_accounts") and app.yt.revoked == "RT" and dbq(app, "SELECT status s FROM posts")[0]["s"] == "draft"


def test_mock_mode_connects_without_google(app, user):
    from app.youtube import MockYouTube
    app.yt = MockYouTube(); r = user.get("/youtube/connect"); assert r.status_code == 302 and dbq(app, "SELECT mock m FROM youtube_accounts")[0]["m"] == 1
    assert "DEMO MODE" in user.get("/dashboard").get_data(as_text=True)


def test_error_page_and_unknown_routes(app, user):
    r = user.get("/nope"); assert r.status_code == 404 and "Not found" in r.get_data(as_text=True)
    assert Client(app).get("/projects").status_code == 302


def test_settings_timezone(app, user):
    user.post("/settings", {"tz": "Europe/London"}, page="/settings"); assert dbq(app, "SELECT tz FROM users")[0]["tz"] == "Europe/London"
    user.post("/settings", {"tz": "Mars/Base"}, page="/settings"); assert dbq(app, "SELECT tz FROM users")[0]["tz"] == "Europe/London"
