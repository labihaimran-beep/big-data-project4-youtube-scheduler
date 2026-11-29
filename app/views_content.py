"""Dashboard, projects, product images, videos, and authenticated media delivery."""
import os
import tempfile
import uuid

from flask import Blueprint, abort, flash, g, redirect, render_template, request, send_file, url_for, current_app as app

from . import db, security
from .storage import StorageError
from .validators import IMAGE_TYPES, VIDEO_TYPES, clean_text, sniff

bp = Blueprint("content", __name__)


def owned(table, rid, where="", args=()):
    row = g.db.execute(f"SELECT * FROM {table} WHERE id=? AND user_id=? {where}", (rid, g.user["id"], *args)).fetchone()
    if row is None:
        abort(404)                                    # 404, not 403: do not reveal that other users' ids exist
    return row


def used_bytes():
    q = "SELECT COALESCE(SUM(size),0) FROM {} WHERE user_id=?"
    return sum(g.db.execute(q.format(t), (g.user["id"],)).fetchone()[0] for t in ("images", "videos"))


def receive_upload(field, allowed, max_bytes, kind):
    """Save the multipart file to a temp file, verify its real type, store it. Returns (key, mime, size, filename)."""
    f = request.files.get(field)
    if not f or not f.filename:
        raise ValueError("Choose a file to upload.")
    fd, tmp = tempfile.mkstemp(dir=app.config["TMP_DIR"], prefix="up_")
    os.close(fd)
    try:
        f.save(tmp)
        size = os.path.getsize(tmp)
        if size == 0:
            raise ValueError("The file is empty.")
        if size > max_bytes:
            raise ValueError(f"The file is larger than {max_bytes // 1024 // 1024} MB.")
        mime = sniff(tmp)
        if mime not in allowed:
            raise ValueError("Unsupported file type. Allowed: " + ", ".join(sorted(e.lstrip(".") for e in allowed.values())) + ".")
        quota = app.config.get("USER_QUOTA_MB", 2048) * 1024 * 1024
        if used_bytes() + size > quota:
            raise ValueError("Storage quota reached. Delete unused files first.")
        key = f"u{g.user['id']}/{kind}/{uuid.uuid4().hex}{allowed[mime]}"
        app.storage.save(key, tmp, mime)
        name = os.path.basename(f.filename.replace("\\", "/"))[:120] or "file"
        return key, mime, size, name
    finally:
        os.unlink(tmp)


# ------------------------------------------------------------------ dashboard
@bp.route("/dashboard")
@security.login_required
def dashboard():
    uid = g.user["id"]
    c = {r["status"]: r["n"] for r in g.db.execute("SELECT status, COUNT(*) n FROM posts WHERE user_id=? GROUP BY status", (uid,))}
    counts = {"scheduled": c.get("scheduled", 0), "pending": c.get("draft", 0) + c.get("publishing", 0),
              "published": c.get("published", 0), "failed": c.get("failed", 0)}
    flt = request.args.get("status", "")
    sql, args = "SELECT p.*, v.filename vfile FROM posts p LEFT JOIN videos v ON v.id=p.video_id WHERE p.user_id=?", [uid]
    if flt in db.STATUSES:
        sql, args = sql + " AND p.status=?", args + [flt]
    posts = g.db.execute(sql + " ORDER BY COALESCE(p.publish_at, p.created_at) DESC LIMIT 100", args).fetchall()
    acct = g.db.execute("SELECT * FROM youtube_accounts WHERE user_id=?", (uid,)).fetchone()
    return render_template("dashboard.html", counts=counts, posts=posts, flt=flt, acct=acct,
                           nvideos=g.db.execute("SELECT COUNT(*) FROM videos WHERE user_id=?", (uid,)).fetchone()[0])


# ------------------------------------------------------------------- projects
@bp.route("/projects", methods=["GET", "POST"])
@security.login_required
def projects():
    if request.method == "POST":
        try:
            name = clean_text(request.form.get("name"), 100, "Project name", True)
            product = clean_text(request.form.get("product_name"), 100, "Product name")
            desc = clean_text(request.form.get("description"), 2000, "Description")
            tags = clean_text(request.form.get("default_tags"), 300, "Tags")
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("content.projects"))
        cur = g.db.execute("INSERT INTO projects(user_id,name,product_name,description,default_tags,created_at) VALUES(?,?,?,?,?,?)",
                           (g.user["id"], name, product, desc, tags, db.iso(db.now_utc())))
        flash("Project created.", "ok")
        return redirect(url_for("content.project", pid=cur.lastrowid))
    rows = g.db.execute("SELECT p.*, (SELECT COUNT(*) FROM images i WHERE i.project_id=p.id) nimg, "
                        "(SELECT COUNT(*) FROM videos v WHERE v.project_id=p.id) nvid FROM projects p WHERE user_id=? ORDER BY id DESC", (g.user["id"],)).fetchall()
    return render_template("projects.html", projects=rows)


@bp.route("/projects/<int:pid>", methods=["GET", "POST"])
@security.login_required
def project(pid):
    p = owned("projects", pid)
    if request.method == "POST":
        try:
            vals = (clean_text(request.form.get("name"), 100, "Project name", True), clean_text(request.form.get("product_name"), 100, "Product name"),
                    clean_text(request.form.get("description"), 2000, "Description"), clean_text(request.form.get("default_tags"), 300, "Tags"))
            g.db.execute("UPDATE projects SET name=?, product_name=?, description=?, default_tags=? WHERE id=?", (*vals, pid))
            flash("Project saved.", "ok")
        except ValueError as e:
            flash(str(e), "error")
        return redirect(url_for("content.project", pid=pid))
    images = g.db.execute("SELECT * FROM images WHERE project_id=? ORDER BY id", (pid,)).fetchall()
    videos = g.db.execute("SELECT * FROM videos WHERE project_id=? ORDER BY id DESC", (pid,)).fetchall()
    return render_template("project.html", p=p, images=images, videos=videos, max_images=app.config["MAX_IMAGES_PER_PROJECT"])


@bp.route("/projects/<int:pid>/delete", methods=["POST"])
@security.login_required
def project_delete(pid):
    owned("projects", pid)
    busy = g.db.execute("SELECT COUNT(*) FROM posts p JOIN videos v ON v.id=p.video_id WHERE v.project_id=? AND p.status IN ('scheduled','publishing')", (pid,)).fetchone()[0]
    if busy:
        flash("Cancel or delete the scheduled posts that use this project's videos first.", "error")
        return redirect(url_for("content.project", pid=pid))
    keys = [r["storage_key"] for r in g.db.execute("SELECT storage_key FROM images WHERE project_id=? UNION ALL SELECT storage_key FROM videos WHERE project_id=?", (pid, pid))]
    g.db.execute("DELETE FROM images WHERE project_id=?", (pid,))
    g.db.execute("DELETE FROM videos WHERE project_id=?", (pid,))
    g.db.execute("DELETE FROM projects WHERE id=?", (pid,))
    _purge(keys)
    flash("Project deleted.", "ok")
    return redirect(url_for("content.projects"))


def _purge(keys):
    for k in keys:
        try:
            app.storage.delete(k)
        except StorageError:
            app.logger.warning("Could not delete stored object %s", k)


@bp.route("/projects/<int:pid>/images", methods=["POST"])
@security.login_required
def image_upload(pid):
    owned("projects", pid)
    if g.db.execute("SELECT COUNT(*) FROM images WHERE project_id=?", (pid,)).fetchone()[0] >= app.config["MAX_IMAGES_PER_PROJECT"]:
        flash(f"A project can hold at most {app.config['MAX_IMAGES_PER_PROJECT']} images.", "error")
        return redirect(url_for("content.project", pid=pid))
    try:
        angle = clean_text(request.form.get("angle"), 60, "Angle label")
        key, mime, size, name = receive_upload("file", IMAGE_TYPES, app.config["MAX_IMAGE_MB"] * 1024 * 1024, "images")
        g.db.execute("INSERT INTO images(user_id,project_id,storage_key,filename,content_type,size,angle,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     (g.user["id"], pid, key, name, mime, size, angle, db.iso(db.now_utc())))
        flash("Image uploaded.", "ok")
    except (ValueError, StorageError) as e:
        flash(str(e), "error")
    return redirect(url_for("content.project", pid=pid))


@bp.route("/images/<int:iid>/delete", methods=["POST"])
@security.login_required
def image_delete(iid):
    im = owned("images", iid)
    g.db.execute("DELETE FROM images WHERE id=?", (iid,))
    _purge([im["storage_key"]])
    flash("Image deleted.", "ok")
    return redirect(url_for("content.project", pid=im["project_id"]))


# --------------------------------------------------------------------- videos
@bp.route("/videos", methods=["GET", "POST"])
@security.login_required
def videos():
    if request.method == "POST":
        try:
            pid = request.form.get("project_id") or None
            if pid:
                owned("projects", int(pid))
            label = clean_text(request.form.get("label"), 100, "Label")
            key, mime, size, name = receive_upload("file", VIDEO_TYPES, app.config["MAX_VIDEO_MB"] * 1024 * 1024, "videos")
            cur = g.db.execute("INSERT INTO videos(user_id,project_id,storage_key,filename,content_type,size,label,created_at) VALUES(?,?,?,?,?,?,?,?)",
                               (g.user["id"], pid, key, name, mime, size, label, db.iso(db.now_utc())))
            flash("Video uploaded. You can preview it and schedule it now.", "ok")
            return redirect(url_for("content.video", vid=cur.lastrowid))
        except (ValueError, StorageError) as e:
            flash(str(e), "error")
        return redirect(url_for("content.videos"))
    rows = g.db.execute("SELECT v.*, p.name pname, (SELECT COUNT(*) FROM posts x WHERE x.video_id=v.id) nposts FROM videos v "
                        "LEFT JOIN projects p ON p.id=v.project_id WHERE v.user_id=? ORDER BY v.id DESC", (g.user["id"],)).fetchall()
    projs = g.db.execute("SELECT id, name FROM projects WHERE user_id=? ORDER BY name", (g.user["id"],)).fetchall()
    return render_template("videos.html", videos=rows, projects=projs, max_mb=app.config["MAX_VIDEO_MB"])


@bp.route("/videos/<int:vid>")
@security.login_required
def video(vid):
    v = owned("videos", vid)
    posts = g.db.execute("SELECT * FROM posts WHERE video_id=? ORDER BY id DESC", (vid,)).fetchall()
    return render_template("video.html", v=v, posts=posts)


@bp.route("/videos/<int:vid>/delete", methods=["POST"])
@security.login_required
def video_delete(vid):
    v = owned("videos", vid)
    if g.db.execute("SELECT COUNT(*) FROM posts WHERE video_id=? AND status IN ('draft','scheduled','publishing')", (vid,)).fetchone()[0]:
        flash("This video is used by a draft or scheduled post. Delete or change that post first.", "error")
        return redirect(url_for("content.video", vid=vid))
    g.db.execute("DELETE FROM videos WHERE id=?", (vid,))
    _purge([v["storage_key"]])
    flash("Video deleted.", "ok")
    return redirect(url_for("content.videos"))


# ---------------------------------------------------------------------- media
@bp.route("/media/<kind>/<int:rid>")
@security.login_required
def media(kind, rid):
    if kind not in ("image", "video"):
        abort(404)
    row = owned("images" if kind == "image" else "videos", rid)
    url = app.storage.presigned_url(row["storage_key"], 600, row["filename"], row["content_type"])
    if url:
        return redirect(url)                           # R2: the browser fetches directly; the file never passes through Flask
    path = app.storage.local_path(row["storage_key"])
    if path is None or not path.exists():
        abort(404)
    return send_file(path, mimetype=row["content_type"], conditional=True, max_age=0)   # supports Range for video seeking
