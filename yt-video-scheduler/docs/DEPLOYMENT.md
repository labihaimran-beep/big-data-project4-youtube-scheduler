# Deployment notes
- Run **one** server process (`gunicorn -w 1 --threads 4 wsgi:app`): the scheduler thread lives in the app process and the login throttle is per-process.
  Several processes would still never double-publish (posts are claimed atomically in SQLite) but would each poll.
- Put it behind HTTPS (reverse proxy / platform TLS) and set `SESSION_COOKIE_SECURE=true`, `OAUTH_REDIRECT_URI=https://...`.
- Set `SECRET_KEY` and `TOKEN_ENCRYPTION_KEY` explicitly and back them up. **Losing the encryption key makes stored YouTube tokens unreadable** (users reconnect).
- Back up `instance/app.db` (SQLite WAL) and, with local storage, `instance/files/`.
- Set `ALLOW_REGISTRATION=false` once your users exist.
- Reverse proxy upload limit must allow `MAX_VIDEO_MB` (e.g. nginx `client_max_body_size 520m;`).
- Scaling out (several servers) means moving SQLite to PostgreSQL and the scheduler to a single worker or a queue; the claim query is the only change needed in `scheduler.py`.
