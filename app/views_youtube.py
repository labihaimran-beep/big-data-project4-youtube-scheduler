"""Connect / disconnect a YouTube channel (Google OAuth 2.0, authorization-code flow with a state check)."""
import secrets
from datetime import timedelta

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for, current_app as app

from . import db, security
from .youtube import YouTubeError

bp = Blueprint("youtube", __name__)


@bp.route("/youtube")
@security.login_required
def status():
    acct = g.db.execute("SELECT * FROM youtube_accounts WHERE user_id=?", (g.user["id"],)).fetchone()
    return render_template("youtube.html", acct=acct, redirect_uri=app.config["OAUTH_REDIRECT_URI"], scopes=app.config["YT_SCOPES"])


def _save(tokens, info, mock):
    now = db.now_utc()
    enc = app.cipher.encrypt
    g.db.execute("DELETE FROM youtube_accounts WHERE user_id=?", (g.user["id"],))
    g.db.execute("INSERT INTO youtube_accounts(user_id,channel_id,channel_title,refresh_token_enc,access_token_enc,access_expires_at,scopes,status,connected_at,mock) VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (g.user["id"], info["id"], info["title"], enc(tokens["refresh_token"]), enc(tokens["access_token"]),
                  db.iso(now + timedelta(seconds=int(tokens.get("expires_in", 3600)))), tokens.get("scope", ""), "connected", db.iso(now), 1 if mock else 0))


@bp.route("/youtube/connect")
@security.login_required
def connect():
    if app.yt.mock:
        t = app.yt.exchange_code("mock")
        _save(t, app.yt.channel_info(t["access_token"]), True)
        flash("Demo channel connected (mock mode: nothing is sent to YouTube).", "ok")
        return redirect(url_for("youtube.status"))
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state
    return redirect(app.yt.auth_url(state))


@bp.route("/youtube/callback")
@security.login_required
def callback():
    expected = session.pop("oauth_state", None)
    if request.args.get("error"):
        flash("Google authorisation was cancelled or denied.", "error")
        return redirect(url_for("youtube.status"))
    if not expected or request.args.get("state") != expected:
        flash("The authorisation response could not be verified. Please try connecting again.", "error")
        return redirect(url_for("youtube.status"))
    try:
        t = app.yt.exchange_code(request.args.get("code", ""))
        info = app.yt.channel_info(t["access_token"])
        _save(t, info, False)
        flash(f"Connected to “{info['title']}”.", "ok")
    except YouTubeError as e:
        flash(str(e), "error")
    return redirect(url_for("youtube.status"))


@bp.route("/youtube/disconnect", methods=["POST"])
@security.login_required
def disconnect():
    a = g.db.execute("SELECT * FROM youtube_accounts WHERE user_id=?", (g.user["id"],)).fetchone()
    if a:
        try:
            app.yt.revoke(app.cipher.decrypt(a["refresh_token_enc"]))
        except ValueError:
            pass
        g.db.execute("DELETE FROM youtube_accounts WHERE id=?", (a["id"],))
        n = g.db.execute("UPDATE posts SET status='draft', next_attempt_at=NULL WHERE user_id=? AND status='scheduled'", (g.user["id"],)).rowcount
        flash("YouTube disconnected and the token deleted." + (f" {n} scheduled post(s) were returned to draft." if n else ""), "ok")
    return redirect(url_for("youtube.status"))
