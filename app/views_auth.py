from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for, current_app as app

from . import db, security
from .validators import valid_tz

bp = Blueprint("auth", __name__)
COMMON_TZ = ["UTC", "Asia/Karachi", "Asia/Dubai", "Asia/Kolkata", "Europe/London", "Europe/Berlin", "America/New_York", "America/Los_Angeles", "Australia/Sydney"]


@bp.route("/")
def index():
    return redirect(url_for("content.dashboard" if g.user else "auth.login"))


@bp.route("/register", methods=["GET", "POST"])
def register():
    if not app.config["ALLOW_REGISTRATION"]:
        flash("Registration is closed.", "warn")
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        pw, tz = request.form.get("password", ""), request.form.get("tz", "UTC")
        err = (None if security.EMAIL_RE.match(email) else "Enter a valid email address.") or security.password_problem(pw) \
            or (None if pw == request.form.get("password2") else "Passwords do not match.") or (None if valid_tz(tz) else "Unknown time zone.")
        if not err and g.db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            err = "An account with this email already exists."
        if err:
            flash(err, "error")
            return render_template("register.html", tzs=COMMON_TZ, email=email), 400
        cur = g.db.execute("INSERT INTO users(email, password_hash, tz, created_at) VALUES(?,?,?,?)", (email, security.hash_password(pw), tz, db.iso(db.now_utc())))
        session.clear()
        session["uid"] = cur.lastrowid
        flash("Welcome! Create a project to get started.", "ok")
        return redirect(url_for("content.dashboard"))
    return render_template("register.html", tzs=COMMON_TZ, email="")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        key = (request.remote_addr, email)
        if app.throttle.blocked(key):
            flash("Too many failed attempts. Try again in 15 minutes.", "error")
            return render_template("login.html"), 429
        u = g.db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if u and security.verify_password(u["password_hash"], request.form.get("password", "")):
            app.throttle.reset(key)
            nxt = security.safe_next(request.args.get("next"))
            session.clear()                                           # new session id on login (fixation)
            session["uid"] = u["id"]
            return redirect(nxt or url_for("content.dashboard"))
        app.throttle.fail(key)
        flash("Wrong email or password.", "error")
        return render_template("login.html"), 401
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/settings", methods=["GET", "POST"])
@security.login_required
def settings():
    if request.method == "POST":
        tz = request.form.get("tz", "")
        if not valid_tz(tz):
            flash("Unknown time zone.", "error")
        else:
            g.db.execute("UPDATE users SET tz=? WHERE id=?", (tz, g.user["id"]))
            flash("Time zone saved. Scheduled times are unchanged; they are shown in the new zone.", "ok")
            return redirect(url_for("auth.settings"))
    return render_template("settings.html", tzs=COMMON_TZ)
