"""Passwords, CSRF, token encryption, login protection."""
import hmac
import re
import secrets
import time
from functools import wraps
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken
from flask import abort, g, redirect, request, session, url_for, flash
from werkzeug.security import check_password_hash, generate_password_hash

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


def hash_password(pw):
    return generate_password_hash(pw)


def verify_password(h, pw):
    return check_password_hash(h, pw)


def password_problem(pw):
    if len(pw) < 10:
        return "Password must be at least 10 characters."
    if not (re.search(r"[A-Za-z]", pw) and re.search(r"\d", pw)):
        return "Password must contain letters and digits."
    return None


class TokenCipher:
    """Encrypts OAuth tokens at rest (Fernet = AES-128-CBC + HMAC-SHA256)."""

    def __init__(self, key):
        self.f = Fernet(key.encode() if isinstance(key, str) else key)

    def encrypt(self, text):
        return self.f.encrypt(text.encode()).decode()

    def decrypt(self, blob):
        try:
            return self.f.decrypt(blob.encode()).decode()
        except InvalidToken as e:
            raise ValueError("Stored token cannot be decrypted (wrong TOKEN_ENCRYPTION_KEY?)") from e


# ---- CSRF -----------------------------------------------------------------
def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]


def csrf_check():
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
        want = session.get("_csrf", "")
        if not want or not hmac.compare_digest(sent, want):
            abort(400, "Invalid or missing CSRF token. Reload the page and try again.")


# ---- login ------------------------------------------------------------------
def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if g.get("user") is None:
            flash("Please log in.", "warn")
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        return view(*a, **kw)
    return wrapped


def safe_next(target):
    """Only allow relative redirects inside this site."""
    if not target:
        return None
    u = urlparse(target)
    return target if (not u.scheme and not u.netloc and target.startswith("/") and not target.startswith("//")) else None


class LoginThrottle:
    """In-memory: 5 failures per (ip,email) per 15 minutes. Per-process; use a shared store when scaling out."""

    def __init__(self, limit=5, window=900):
        self.limit, self.window, self.hits = limit, window, {}

    def _recent(self, key):
        now = time.time()
        self.hits[key] = [t for t in self.hits.get(key, []) if now - t < self.window]
        return self.hits[key]

    def blocked(self, key):
        return len(self._recent(key)) >= self.limit

    def fail(self, key):
        self._recent(key).append(time.time())

    def reset(self, key):
        self.hits.pop(key, None)
