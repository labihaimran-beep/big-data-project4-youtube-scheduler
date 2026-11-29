"""Background publishing. run_due() is a plain function (easy to test); SchedulerThread just calls it on a timer.

Safety properties
* A post is *claimed* with one atomic UPDATE (status scheduled -> publishing), so two workers never publish the same post.
* The YouTube video id is stored the moment the upload succeeds, before any other step.
* Failures are classified: transient -> exponential back-off, quota -> long delay, auth -> channel marked 'needs_reauth',
  permanent -> failed immediately. After MAX_ATTEMPTS the post is 'failed' and the user can press Retry.
* Posts stuck in 'publishing' after a crash are recovered (see recover_stuck).
"""
import logging
import mimetypes
import os
import tempfile
import threading
from datetime import timedelta

from . import db
from .storage import StorageError
from .youtube import YouTubeError

log = logging.getLogger("scheduler")


def _tags(s):
    return [t.strip() for t in (s or "").split(",") if t.strip()]


def recover_stuck(conn, cfg, now):
    cutoff = db.iso(now - timedelta(minutes=cfg["STUCK_AFTER_MIN"]))
    n = 0
    for p in conn.execute("SELECT id, youtube_video_id FROM posts WHERE status='publishing' AND locked_at < ?", (cutoff,)).fetchall():
        if p["youtube_video_id"]:                                   # upload had finished: do not upload again
            conn.execute("UPDATE posts SET status='published', locked_at=NULL, published_at=?, youtube_url=?, updated_at=? WHERE id=?",
                         (db.iso(now), f"https://www.youtube.com/watch?v={p['youtube_video_id']}", db.iso(now), p["id"]))
            db.log_event(conn, p["id"], "Recovered after a crash: upload had already completed.", now)
        else:
            conn.execute("UPDATE posts SET status='scheduled', locked_at=NULL, next_attempt_at=NULL, updated_at=? WHERE id=?", (db.iso(now), p["id"]))
            db.log_event(conn, p["id"], "Recovered after a crash; publishing will be retried. Check the channel for a duplicate.", now)
        n += 1
    return n


def _access_token(conn, acct, cipher, yt, now):
    exp = db.parse_iso(acct["access_expires_at"]) if acct["access_expires_at"] else None
    if acct["access_token_enc"] and exp and exp - now > timedelta(seconds=120):
        return cipher.decrypt(acct["access_token_enc"])
    t = yt.refresh(cipher.decrypt(acct["refresh_token_enc"]))
    conn.execute("UPDATE youtube_accounts SET access_token_enc=?, access_expires_at=? WHERE id=?",
                 (cipher.encrypt(t["access_token"]), db.iso(now + timedelta(seconds=int(t.get("expires_in", 3600)))), acct["id"]))
    return t["access_token"]


def _finish_failed(conn, post, cfg, now, err, kind):
    pid, attempts = post["id"], post["attempts"]
    if kind in ("transient", "quota") and attempts < cfg["MAX_ATTEMPTS"]:
        wait = cfg["QUOTA_RETRY_MIN"] if kind == "quota" else cfg["RETRY_BACKOFF_MIN"][min(attempts - 1, len(cfg["RETRY_BACKOFF_MIN"]) - 1)]
        conn.execute("UPDATE posts SET status='scheduled', locked_at=NULL, next_attempt_at=?, error=?, updated_at=? WHERE id=?",
                     (db.iso(now + timedelta(minutes=wait)), str(err)[:500], db.iso(now), pid))
        db.log_event(conn, pid, f"Attempt {attempts} failed ({err}). Retrying in {wait} min.", now)
        return "retry"
    conn.execute("UPDATE posts SET status='failed', locked_at=NULL, next_attempt_at=NULL, error=?, updated_at=? WHERE id=?",
                 (str(err)[:500], db.iso(now), pid))
    db.log_event(conn, pid, f"Failed: {err}", now)
    return "failed"


def process_post(conn, post, cfg, storage, yt, cipher, now_fn):
    """Publish one claimed post. Returns 'published' | 'retry' | 'failed'."""
    pid, now = post["id"], now_fn()
    video = conn.execute("SELECT * FROM videos WHERE id=?", (post["video_id"],)).fetchone() if post["video_id"] else None
    acct = conn.execute("SELECT * FROM youtube_accounts WHERE user_id=?", (post["user_id"],)).fetchone()
    if not video:
        return _finish_failed(conn, post, cfg, now, "The video file was deleted.", "permanent")
    if not acct:
        return _finish_failed(conn, post, cfg, now, "No YouTube channel is connected.", "permanent")
    if acct["status"] != "connected":
        return _finish_failed(conn, post, cfg, now, "YouTube authorisation expired. Reconnect your channel, then press Retry.", "permanent")
    tmpdir = tempfile.mkdtemp(prefix="pub_", dir=cfg["TMP_DIR"])
    try:
        token = _access_token(conn, acct, cipher, yt, now)
        path = os.path.join(tmpdir, "video")
        storage.download(video["storage_key"], path)
        meta = {"title": post["title"], "description": post["description"], "tags": _tags(post["tags"]),
                "privacy": post["visibility"], "made_for_kids": bool(post["made_for_kids"])}
        vid = yt.upload_video(token, path, meta, video["content_type"])
        url = f"https://www.youtube.com/watch?v={vid}"
        conn.execute("UPDATE posts SET youtube_video_id=?, youtube_url=?, updated_at=? WHERE id=?", (vid, url, db.iso(now), pid))   # persist first
        db.log_event(conn, pid, f"Uploaded to YouTube as {vid}.", now_fn())
        if post["thumbnail_image_id"]:
            img = conn.execute("SELECT * FROM images WHERE id=?", (post["thumbnail_image_id"],)).fetchone()
            try:
                if img:
                    tpath = os.path.join(tmpdir, "thumb")
                    storage.download(img["storage_key"], tpath)
                    yt.set_thumbnail(token, vid, tpath, img["content_type"])
                    db.log_event(conn, pid, "Thumbnail set.", now_fn())
            except (YouTubeError, StorageError) as e:
                db.log_event(conn, pid, f"Video is live but the thumbnail was not set: {e}", now_fn())
        done = now_fn()
        conn.execute("UPDATE posts SET status='published', locked_at=NULL, error=NULL, published_at=?, updated_at=? WHERE id=?",
                     (db.iso(done), db.iso(done), pid))
        late = (done - db.parse_iso(post["publish_at"])).total_seconds() if post["publish_at"] else 0
        db.log_event(conn, pid, "Published." + (f" ({int(late // 60)} min after the scheduled time)" if late > 300 else ""), done)
        return "published"
    except YouTubeError as e:
        if e.kind == "auth":
            conn.execute("UPDATE youtube_accounts SET status='needs_reauth' WHERE id=?", (acct["id"],))
            return _finish_failed(conn, post, cfg, now_fn(), "YouTube authorisation expired. Reconnect your channel, then press Retry.", "permanent")
        return _finish_failed(conn, post, cfg, now_fn(), e, e.kind if e.kind in ("transient", "quota") else "permanent")
    except StorageError as e:
        return _finish_failed(conn, post, cfg, now_fn(), f"Storage problem: {e}", "transient")
    except ValueError as e:                                          # undecryptable token etc.
        return _finish_failed(conn, post, cfg, now_fn(), str(e), "permanent")
    finally:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


def run_due(conn, cfg, storage, yt, cipher, now_fn=db.now_utc, limit=10):
    """One scheduler tick. Returns {post_id: outcome}."""
    now = now_fn()
    os.makedirs(cfg["TMP_DIR"], exist_ok=True)
    recover_stuck(conn, cfg, now)
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM posts WHERE status='scheduled' AND publish_at<=? AND (next_attempt_at IS NULL OR next_attempt_at<=?) ORDER BY publish_at LIMIT ?",
        (db.iso(now), db.iso(now), limit))]
    out = {}
    for pid in ids:
        cur = conn.execute("UPDATE posts SET status='publishing', locked_at=?, attempts=attempts+1, updated_at=? WHERE id=? AND status='scheduled'",
                           (db.iso(now), db.iso(now), pid))
        if cur.rowcount != 1:
            continue                                                  # someone else claimed it
        post = conn.execute("SELECT * FROM posts WHERE id=?", (pid,)).fetchone()
        db.log_event(conn, pid, f"Publishing started (attempt {post['attempts']}).", now)
        out[pid] = process_post(conn, post, cfg, storage, yt, cipher, now_fn)
    return out


class SchedulerThread(threading.Thread):
    def __init__(self, cfg, storage, yt, cipher):
        super().__init__(daemon=True, name="publish-scheduler")
        self.cfg, self.storage, self.yt, self.cipher = cfg, storage, yt, cipher
        self._stop_evt = threading.Event()

    def run(self):
        conn = db.connect(self.cfg["DATABASE"])
        log.info("Scheduler started (every %ss)", self.cfg["SCHEDULER_INTERVAL"])
        while not self._stop_evt.is_set():
            try:
                res = run_due(conn, self.cfg, self.storage, self.yt, self.cipher)
                if res:
                    log.info("Scheduler tick: %s", res)
            except Exception:                                         # never let the loop die
                log.exception("Scheduler tick failed")
            self._stop_evt.wait(self.cfg["SCHEDULER_INTERVAL"])
        conn.close()

    def stop(self):
        self._stop_evt.set()
