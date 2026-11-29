import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, g, render_template, request, session

from . import db, security
from .config import load_config
from .storage import make_storage
from .youtube import make_youtube


def create_app(overrides=None, storage=None, yt=None):
    app = Flask(__name__)
    cfg = load_config(overrides)
    app.config.update(cfg)
    Path(cfg["DATA_DIR"]).mkdir(parents=True, exist_ok=True)
    Path(cfg["TMP_DIR"]).mkdir(parents=True, exist_ok=True)
    conn = db.connect(cfg["DATABASE"])
    db.init_db(conn)
    conn.close()
    app.storage = storage or make_storage(cfg)
    app.yt = yt or make_youtube(cfg)
    app.cipher = security.TokenCipher(cfg["TOKEN_ENCRYPTION_KEY"])
    app.throttle = security.LoginThrottle()

    @app.before_request
    def _setup():
        g.db = db.connect(app.config["DATABASE"]) if "db" not in g else g.db
        g.user = None
        uid = session.get("uid")
        if uid:
            g.user = g.db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if g.user is None:
                session.clear()
        security.csrf_check()

    @app.teardown_request
    def _close(exc):
        c = g.pop("db", None)
        if c is not None:
            c.close()

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data: https:; media-src 'self' https:; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'")
        if request.path.startswith(("/media/", "/dashboard", "/posts", "/youtube")):
            resp.headers.setdefault("Cache-Control", "private, no-store")
        return resp

    @app.context_processor
    def _ctx():
        return {"csrf_token": security.csrf_token, "yt_mock": app.yt.mock, "storage_name": app.storage.name}

    @app.template_filter("local")
    def _local(iso_s, fmt="%d %b %Y, %H:%M"):
        if not iso_s:
            return "—"
        tz = g.user["tz"] if g.get("user") else "UTC"
        from .validators import utc_to_local
        return utc_to_local(db.parse_iso(iso_s), tz).strftime(fmt)

    @app.template_filter("size")
    def _size(n):
        for u in ("B", "KB", "MB", "GB"):
            if n < 1024 or u == "GB":
                return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
            n /= 1024

    from . import views_auth, views_content, views_posts, views_youtube
    for m in (views_auth, views_content, views_posts, views_youtube):
        app.register_blueprint(m.bp)

    for code, msg in ((400, "Bad request"), (403, "Not allowed"), (404, "Not found"), (413, "File too large")):
        app.register_error_handler(code, lambda e, code=code, msg=msg: (render_template("error.html", code=code, msg=msg, detail=getattr(e, "description", "")), code))

    @app.errorhandler(500)
    def _500(e):
        return render_template("error.html", code=500, msg="Something went wrong", detail=""), 500

    if cfg["SCHEDULER_ENABLED"] and not cfg["TESTING"] and (not app.debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true"):
        from .scheduler import SchedulerThread
        app.scheduler = SchedulerThread(cfg, app.storage, app.yt, app.cipher)
        app.scheduler.start()
    logging.getLogger("scheduler").setLevel(logging.INFO)
    return app
