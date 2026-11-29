"""Posts = a video plus YouTube metadata plus a publishing time."""
from datetime import timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for, current_app as app

from . import db, security
from .validators import THUMB_MAX_BYTES, THUMB_TYPES, local_to_utc, validate_post_fields, utc_to_local
from .views_content import owned

bp = Blueprint("posts", __name__)
EDITABLE = ("draft", "scheduled", "failed")


def _thumb_choices(video):
    if not video["project_id"]:
        return []
    return g.db.execute("SELECT * FROM images WHERE project_id=? AND user_id=? AND content_type IN (?,?) AND size<=? ORDER BY id",
                        (video["project_id"], g.user["id"], *THUMB_TYPES, THUMB_MAX_BYTES)).fetchall()


def _apply(form, post_id=None, video=None):
    """Validate the form; returns (fields, utc_datetime_or_None). Raises ValueError with a user-facing message."""
    f = validate_post_fields(form)
    tid = form.get("thumbnail_image_id") or None
    if tid:
        ok = g.db.execute("SELECT 1 FROM images i JOIN videos v ON v.project_id=i.project_id WHERE i.id=? AND v.id=? AND i.user_id=? AND i.content_type IN (?,?) AND i.size<=?",
                          (tid, video["id"], g.user["id"], *THUMB_TYPES, THUMB_MAX_BYTES)).fetchone()
        if not ok:
            raise ValueError("Pick a thumbnail from this project's JPEG/PNG images (max 2 MB).")
    f["thumbnail_image_id"] = int(tid) if tid else None
    when = None
    if form.get("action") == "schedule":
        when = local_to_utc(form.get("date"), form.get("time"), g.user["tz"])
        if when < db.now_utc() + timedelta(seconds=app.config["MIN_LEAD_SECONDS"]):
            raise ValueError("Choose a time in the future (at least a minute from now).")
    return f, when


def _quota_note(when):
    """Soft warning: default YouTube quota allows about 6 uploads a day."""
    tz = g.user["tz"]
    day = utc_to_local(when, tz).date()
    n = 0
    for r in g.db.execute("SELECT publish_at FROM posts WHERE user_id=? AND status IN ('scheduled','publishing') AND publish_at IS NOT NULL", (g.user["id"],)):
        if utc_to_local(db.parse_iso(r["publish_at"]), tz).date() == day:
            n += 1
    if n >= app.config["YT_DAILY_UPLOAD_WARNING"]:
        flash(f"You now have {n} uploads scheduled on {day:%d %b}. A new Google API project allows only about {app.config['YT_DAILY_UPLOAD_WARNING']} uploads per day; extra ones may fail with 'quota' and be retried later.", "warn")


@bp.route("/posts/new/<int:vid>", methods=["GET", "POST"])
@security.login_required
def new(vid):
    v = owned("videos", vid)
    pr = g.db.execute("SELECT * FROM projects WHERE id=?", (v["project_id"],)).fetchone() if v["project_id"] else None
    if request.method == "POST":
        try:
            f, when = _apply(request.form, video=v)
        except ValueError as e:
            flash(str(e), "error")
            return render_template("post_form.html", v=v, p=None, form=request.form, thumbs=_thumb_choices(v), mode="new"), 400
        now = db.iso(db.now_utc())
        status = "scheduled" if when else "draft"
        cur = g.db.execute("INSERT INTO posts(user_id,video_id,thumbnail_image_id,title,description,tags,visibility,made_for_kids,publish_at,status,created_at,updated_at) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (g.user["id"], vid, f["thumbnail_image_id"], f["title"], f["description"], f["tags"], f["visibility"],
                                                              f["made_for_kids"], db.iso(when) if when else None, status, now, now))
        db.log_event(g.db, cur.lastrowid, "Scheduled." if when else "Saved as draft.")
        flash("Scheduled." if when else "Saved as draft.", "ok")
        if when:
            _quota_note(when)
        return redirect(url_for("posts.detail", pid=cur.lastrowid))
    defaults = {"title": (pr["product_name"] or pr["name"]) if pr else v["label"] or v["filename"], "description": pr["description"] if pr else "",
                "tags": pr["default_tags"] if pr else "", "visibility": "private"}
    return render_template("post_form.html", v=v, p=None, form=defaults, thumbs=_thumb_choices(v), mode="new")


@bp.route("/posts/<int:pid>")
@security.login_required
def detail(pid):
    p = owned("posts", pid)
    v = g.db.execute("SELECT * FROM videos WHERE id=?", (p["video_id"],)).fetchone() if p["video_id"] else None
    ev = g.db.execute("SELECT * FROM post_events WHERE post_id=? ORDER BY id DESC", (pid,)).fetchall()
    return render_template("post.html", p=p, v=v, events=ev, acct=g.db.execute("SELECT * FROM youtube_accounts WHERE user_id=?", (g.user["id"],)).fetchone())


@bp.route("/posts/<int:pid>/edit", methods=["GET", "POST"])
@security.login_required
def edit(pid):
    p = owned("posts", pid)
    if p["status"] not in EDITABLE:
        flash("This post can no longer be edited.", "error")
        return redirect(url_for("posts.detail", pid=pid))
    v = owned("videos", p["video_id"]) if p["video_id"] else None
    if v is None:
        flash("The video of this post was deleted; create a new post from another video.", "error")
        return redirect(url_for("posts.detail", pid=pid))
    if request.method == "POST":
        try:
            f, when = _apply(request.form, pid, v)
        except ValueError as e:
            flash(str(e), "error")
            return render_template("post_form.html", v=v, p=p, form=request.form, thumbs=_thumb_choices(v), mode="edit"), 400
        status = "scheduled" if when else "draft"
        res = g.db.execute("UPDATE posts SET title=?,description=?,tags=?,visibility=?,made_for_kids=?,thumbnail_image_id=?,publish_at=?,status=?,attempts=0,next_attempt_at=NULL,error=NULL,updated_at=? "
                           "WHERE id=? AND status IN ('draft','scheduled','failed')",
                           (f["title"], f["description"], f["tags"], f["visibility"], f["made_for_kids"], f["thumbnail_image_id"], db.iso(when) if when else None,
                            status, db.iso(db.now_utc()), pid))
        if res.rowcount == 0:                           # the scheduler claimed it between our read and write
            flash("Publishing has just started; the post can no longer be edited.", "error")
            return redirect(url_for("posts.detail", pid=pid))
        db.log_event(g.db, pid, "Edited and scheduled." if when else "Edited; saved as draft (not scheduled).")
        flash("Saved." + (" Scheduled." if when else " It is a draft until you choose a time."), "ok")
        if when:
            _quota_note(when)
        return redirect(url_for("posts.detail", pid=pid))
    form = dict(p)
    if p["publish_at"]:
        loc = utc_to_local(db.parse_iso(p["publish_at"]), g.user["tz"])
        form.update(date=loc.strftime("%Y-%m-%d"), time=loc.strftime("%H:%M"))
    form["made_for_kids"] = "yes" if p["made_for_kids"] else ""
    return render_template("post_form.html", v=v, p=p, form=form, thumbs=_thumb_choices(v), mode="edit")


def _change(pid, sql, args, ok_from, msg, event):
    p = owned("posts", pid)
    if p["status"] not in ok_from:
        flash("That is not possible in the post's current state.", "error")
        return redirect(url_for("posts.detail", pid=pid))
    ph = ",".join("?" * len(ok_from))
    r = g.db.execute(f"UPDATE posts SET {sql}, updated_at=? WHERE id=? AND status IN ({ph})", (*args, db.iso(db.now_utc()), pid, *ok_from))
    if r.rowcount:
        db.log_event(g.db, pid, event)
        flash(msg, "ok")
    else:
        flash("Publishing has just started; nothing was changed.", "error")
    return redirect(url_for("posts.detail", pid=pid))


@bp.route("/posts/<int:pid>/unschedule", methods=["POST"])
@security.login_required
def unschedule(pid):
    return _change(pid, "status='draft', publish_at=NULL, next_attempt_at=NULL", (), ("scheduled",), "Unscheduled. It is now a draft.", "Unscheduled by user.")


@bp.route("/posts/<int:pid>/publish-now", methods=["POST"])
@security.login_required
def publish_now(pid):
    p = owned("posts", pid)
    if not g.db.execute("SELECT 1 FROM youtube_accounts WHERE user_id=? AND status='connected'", (g.user["id"],)).fetchone():
        flash("Connect your YouTube channel first.", "error")
        return redirect(url_for("posts.detail", pid=pid))
    return _change(pid, "status='scheduled', publish_at=?, attempts=0, next_attempt_at=NULL, error=NULL", (db.iso(db.now_utc()),), ("draft", "scheduled", "failed"),
                   "Queued. It will be published within a few seconds.", "Publish now requested.")


@bp.route("/posts/<int:pid>/retry", methods=["POST"])
@security.login_required
def retry(pid):
    return _change(pid, "status='scheduled', publish_at=?, attempts=0, next_attempt_at=NULL, error=NULL", (db.iso(db.now_utc()),), ("failed",),
                   "Queued for another attempt.", "Retry requested by user.")


@bp.route("/posts/<int:pid>/delete", methods=["POST"])
@security.login_required
def delete(pid):
    p = owned("posts", pid)
    if p["status"] == "publishing":
        flash("It is being published right now. Try again in a minute.", "error")
        return redirect(url_for("posts.detail", pid=pid))
    r = g.db.execute("DELETE FROM posts WHERE id=? AND user_id=? AND status!='publishing'", (pid, g.user["id"]))
    flash("Post deleted." + (" (The video on YouTube is not removed.)" if p["status"] == "published" else ""), "ok" if r.rowcount else "error")
    return redirect(url_for("content.dashboard"))
