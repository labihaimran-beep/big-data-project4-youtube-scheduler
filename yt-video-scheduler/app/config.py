"""Configuration read from environment variables (see .env.example)."""
import os
import secrets
from pathlib import Path


def _bool(v, default=False):
    return default if v is None else str(v).strip().lower() in ("1", "true", "yes", "on")


def _persisted_secret(path: Path, maker):
    """Dev convenience: create a secret once and keep it in instance/ (never in git)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(maker())
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return path.read_text().strip()


def load_config(overrides=None):
    env = os.environ.get
    base = Path(env("APP_DATA_DIR", Path(__file__).resolve().parents[1] / "instance"))
    cfg = {
        "DATA_DIR": str(base),
        "DATABASE": env("DATABASE_PATH", str(base / "app.db")),
        "TMP_DIR": env("TMP_DIR", str(base / "tmp")),
        # storage
        "STORAGE_BACKEND": env("STORAGE_BACKEND", "local"),            # local | r2
        "LOCAL_STORAGE_DIR": env("LOCAL_STORAGE_DIR", str(base / "files")),
        "R2_ACCOUNT_ID": env("R2_ACCOUNT_ID", ""),
        "R2_ACCESS_KEY_ID": env("R2_ACCESS_KEY_ID", ""),
        "R2_SECRET_ACCESS_KEY": env("R2_SECRET_ACCESS_KEY", ""),
        "R2_BUCKET": env("R2_BUCKET", ""),
        "R2_ENDPOINT": env("R2_ENDPOINT", ""),                         # optional override (tests)
        # YouTube / Google
        "YOUTUBE_MODE": env("YOUTUBE_MODE", "mock"),                   # mock | live
        "GOOGLE_CLIENT_ID": env("GOOGLE_CLIENT_ID", ""),
        "GOOGLE_CLIENT_SECRET": env("GOOGLE_CLIENT_SECRET", ""),
        "OAUTH_REDIRECT_URI": env("OAUTH_REDIRECT_URI", "http://localhost:5000/youtube/callback"),
        "GOOGLE_AUTH_URL": "https://accounts.google.com/o/oauth2/v2/auth",
        "GOOGLE_TOKEN_URL": "https://oauth2.googleapis.com/token",
        "GOOGLE_REVOKE_URL": "https://oauth2.googleapis.com/revoke",
        "YT_API_BASE": "https://www.googleapis.com",
        "YT_SCOPES": ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"],
        "YT_CHUNK_BYTES": 8 * 1024 * 1024,                             # must be a multiple of 256 KiB
        "YT_CHUNK_RETRIES": 5,
        "YT_RETRY_SLEEP": 2.0,
        "YT_DAILY_UPLOAD_WARNING": 6,                                  # default quota 10,000 / 1,600 per upload
        # limits
        "MAX_VIDEO_MB": int(env("MAX_VIDEO_MB", "500")),
        "MAX_IMAGE_MB": int(env("MAX_IMAGE_MB", "10")),
        "MAX_IMAGES_PER_PROJECT": int(env("MAX_IMAGES_PER_PROJECT", "12")),
        # scheduler
        "SCHEDULER_ENABLED": _bool(env("SCHEDULER_ENABLED"), True),
        "SCHEDULER_INTERVAL": float(env("SCHEDULER_INTERVAL", "15")),
        "MAX_ATTEMPTS": int(env("MAX_ATTEMPTS", "3")),
        "RETRY_BACKOFF_MIN": [1, 5, 15],
        "QUOTA_RETRY_MIN": 360,
        "STUCK_AFTER_MIN": 60,
        "MIN_LEAD_SECONDS": 60,                                        # schedule must be at least this far ahead
        # web
        "ALLOW_REGISTRATION": _bool(env("ALLOW_REGISTRATION"), True),
        "SESSION_COOKIE_SECURE": _bool(env("SESSION_COOKIE_SECURE"), False),
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "TESTING": False,
    }
    cfg["MAX_CONTENT_LENGTH"] = (cfg["MAX_VIDEO_MB"] + 5) * 1024 * 1024
    if overrides:
        cfg.update(overrides)
    d = Path(cfg["DATA_DIR"])
    cfg["SECRET_KEY"] = cfg.get("SECRET_KEY") or env("SECRET_KEY") or _persisted_secret(d / "secret_key", lambda: secrets.token_hex(32))
    if not cfg.get("TOKEN_ENCRYPTION_KEY"):
        from cryptography.fernet import Fernet
        cfg["TOKEN_ENCRYPTION_KEY"] = env("TOKEN_ENCRYPTION_KEY") or _persisted_secret(d / "token_key", lambda: Fernet.generate_key().decode())
    return cfg
