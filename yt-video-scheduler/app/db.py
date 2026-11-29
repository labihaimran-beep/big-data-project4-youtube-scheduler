"""SQLite access. Times are stored as UTC ISO strings 'YYYY-MM-DDTHH:MM:SSZ' (sortable, unambiguous)."""
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
  tz TEXT NOT NULL DEFAULT 'UTC', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS youtube_accounts(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
  channel_id TEXT NOT NULL, channel_title TEXT NOT NULL,
  refresh_token_enc TEXT NOT NULL, access_token_enc TEXT, access_expires_at TEXT,
  scopes TEXT, status TEXT NOT NULL DEFAULT 'connected', connected_at TEXT NOT NULL, mock INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL, product_name TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
  default_tags TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS images(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  storage_key TEXT NOT NULL, filename TEXT NOT NULL, content_type TEXT NOT NULL, size INTEGER NOT NULL,
  angle TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS videos(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
  storage_key TEXT NOT NULL, filename TEXT NOT NULL, content_type TEXT NOT NULL, size INTEGER NOT NULL,
  label TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS posts(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  video_id INTEGER REFERENCES videos(id) ON DELETE SET NULL,
  thumbnail_image_id INTEGER REFERENCES images(id) ON DELETE SET NULL,
  title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '',
  visibility TEXT NOT NULL DEFAULT 'private', made_for_kids INTEGER NOT NULL DEFAULT 0,
  publish_at TEXT, status TEXT NOT NULL DEFAULT 'draft',
  attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT, locked_at TEXT,
  youtube_video_id TEXT, youtube_url TEXT, error TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, published_at TEXT);
CREATE INDEX IF NOT EXISTS ix_posts_due ON posts(status, publish_at);
CREATE INDEX IF NOT EXISTS ix_posts_user ON posts(user_id, status);
CREATE TABLE IF NOT EXISTS post_events(
  id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
  at TEXT NOT NULL, message TEXT NOT NULL);
"""
STATUSES = ("draft", "scheduled", "publishing", "published", "failed")


def now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if s else None


def connect(path):
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)   # autocommit; we use explicit BEGIN where needed
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db(conn):
    conn.executescript(SCHEMA)


def log_event(conn, post_id, message, at=None):
    conn.execute("INSERT INTO post_events(post_id, at, message) VALUES(?,?,?)", (post_id, iso(at or now_utc()), message[:500]))
