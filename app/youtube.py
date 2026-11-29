"""Google OAuth 2.0 + YouTube Data API v3 client (plain REST via requests) and a mock for demos/tests.

Upload uses the documented *resumable* protocol: start a session, send 8 MiB chunks, and on a failed chunk ask the
server how much it has (PUT with 'Content-Range: bytes */total') before continuing.
"""
import time
from urllib.parse import urlencode

import requests


class YouTubeError(Exception):
    """kind: transient | quota | auth | permanent"""

    def __init__(self, message, kind="transient", status=None, reason=None):
        super().__init__(message)
        self.kind, self.status, self.reason = kind, status, reason


def _classify(resp):
    try:
        err = resp.json().get("error", {})
    except ValueError:
        err = {}
    if isinstance(err, str):                                   # OAuth endpoint style {"error": "invalid_grant"}
        reason, msg = err, resp.json().get("error_description", err)
    else:
        reason = (err.get("errors") or [{}])[0].get("reason") or err.get("status") or ""
        msg = err.get("message") or resp.text[:200]
    s = resp.status_code
    if s == 401 or reason in ("invalid_grant", "authError", "invalid_token", "unauthorized_client"):
        return YouTubeError(f"Google rejected the stored authorisation ({reason or s}). Reconnect YouTube.", "auth", s, reason)
    if reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "uploadLimitExceeded"):
        return YouTubeError(f"YouTube quota/limit reached ({reason}). It will be retried later.", "quota", s, reason)
    if s in (408, 429) or s >= 500:
        return YouTubeError(f"YouTube temporary error (HTTP {s}).", "transient", s, reason)
    return YouTubeError(f"YouTube refused the request: {msg} ({reason or s})", "permanent", s, reason)


def _net(e):
    return YouTubeError(f"Network problem talking to Google ({e.__class__.__name__}).", "transient")


class LiveYouTube:
    mock = False

    def __init__(self, cfg, http=None, sleep=time.sleep):
        self.c, self.http, self.sleep = cfg, http or requests.Session(), sleep
        if not (cfg["GOOGLE_CLIENT_ID"] and cfg["GOOGLE_CLIENT_SECRET"]):
            raise YouTubeError("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are not set.", "permanent")

    # ---- OAuth -------------------------------------------------------------
    def auth_url(self, state):
        q = {"client_id": self.c["GOOGLE_CLIENT_ID"], "redirect_uri": self.c["OAUTH_REDIRECT_URI"], "response_type": "code",
             "scope": " ".join(self.c["YT_SCOPES"]), "access_type": "offline", "prompt": "consent",
             "include_granted_scopes": "true", "state": state}
        return f"{self.c['GOOGLE_AUTH_URL']}?{urlencode(q)}"

    def _token(self, data):
        try:
            r = self.http.post(self.c["GOOGLE_TOKEN_URL"], data=data, timeout=30)
        except requests.RequestException as e:
            raise _net(e)
        if r.status_code != 200:
            raise _classify(r)
        return r.json()

    def exchange_code(self, code):
        t = self._token({"code": code, "client_id": self.c["GOOGLE_CLIENT_ID"], "client_secret": self.c["GOOGLE_CLIENT_SECRET"],
                         "redirect_uri": self.c["OAUTH_REDIRECT_URI"], "grant_type": "authorization_code"})
        if "refresh_token" not in t:
            raise YouTubeError("Google did not return a refresh token. Remove this app at myaccount.google.com/permissions and connect again.", "permanent")
        return t

    def refresh(self, refresh_token):
        return self._token({"refresh_token": refresh_token, "client_id": self.c["GOOGLE_CLIENT_ID"],
                            "client_secret": self.c["GOOGLE_CLIENT_SECRET"], "grant_type": "refresh_token"})

    def revoke(self, token):
        try:
            self.http.post(self.c["GOOGLE_REVOKE_URL"], data={"token": token}, timeout=15)
        except requests.RequestException:
            pass                                               # best effort; the local copy is deleted regardless

    # ---- API ---------------------------------------------------------------
    def _auth(self, token, **extra):
        return {"Authorization": f"Bearer {token}", **extra}

    def channel_info(self, access_token):
        try:
            r = self.http.get(f"{self.c['YT_API_BASE']}/youtube/v3/channels", params={"part": "id,snippet", "mine": "true"},
                              headers=self._auth(access_token), timeout=30)
        except requests.RequestException as e:
            raise _net(e)
        if r.status_code != 200:
            raise _classify(r)
        items = r.json().get("items") or []
        if not items:
            raise YouTubeError("This Google account has no YouTube channel. Create one at youtube.com first.", "permanent")
        return {"id": items[0]["id"], "title": items[0]["snippet"]["title"]}

    def upload_video(self, access_token, file_path, meta, content_type="video/mp4"):
        """meta: title, description, tags(list), category_id, privacy, made_for_kids. Returns the YouTube video id."""
        import os
        total = os.path.getsize(file_path)
        body = {"snippet": {"title": meta["title"], "description": meta.get("description", ""), "tags": meta.get("tags", []),
                            "categoryId": str(meta.get("category_id", "22"))},
                "status": {"privacyStatus": meta.get("privacy", "private"), "selfDeclaredMadeForKids": bool(meta.get("made_for_kids", False))}}
        try:
            r = self.http.post(f"{self.c['YT_API_BASE']}/upload/youtube/v3/videos", params={"uploadType": "resumable", "part": "snippet,status"},
                               json=body, timeout=60, headers=self._auth(access_token, **{"X-Upload-Content-Length": str(total), "X-Upload-Content-Type": content_type}))
        except requests.RequestException as e:
            raise _net(e)
        if r.status_code != 200 or not r.headers.get("Location"):
            raise _classify(r)
        session_url, chunk, retries = r.headers["Location"], self.c["YT_CHUNK_BYTES"], 0
        offset = 0
        with open(file_path, "rb") as fh:
            while True:
                fh.seek(offset)
                data = fh.read(chunk)
                end = offset + len(data) - 1
                headers = {"Content-Length": str(len(data)), "Content-Type": content_type,
                           "Content-Range": f"bytes {offset}-{end}/{total}" if data else f"bytes */{total}"}
                try:
                    r = self.http.put(session_url, data=data, headers=headers, timeout=(15, 300))
                    status = r.status_code
                except requests.RequestException:
                    r, status = None, 599
                if status in (200, 201):
                    vid = r.json().get("id")
                    if not vid:
                        raise YouTubeError("YouTube finished the upload but returned no video id.", "permanent")
                    return vid
                if status == 308:                              # chunk accepted, continue after the last received byte
                    offset = self._next_offset(r, offset)
                    retries = 0
                    continue
                if status in (404, 410):
                    raise YouTubeError("Upload session expired; it will start again on the next attempt.", "transient", status)
                if status in (408, 429, 500, 502, 503, 504, 599):
                    retries += 1
                    if retries > self.c["YT_CHUNK_RETRIES"]:
                        raise _classify(r) if r is not None else YouTubeError("Upload interrupted repeatedly.", "transient")
                    self.sleep(min(self.c["YT_RETRY_SLEEP"] * 2 ** (retries - 1), 60))
                    offset = self._query_offset(session_url, total, offset)
                    if offset >= total:                        # server already has everything; ask for the final response
                        offset = total
                    continue
                raise _classify(r)

    def _query_offset(self, session_url, total, fallback):
        try:
            r = self.http.put(session_url, data=b"", headers={"Content-Length": "0", "Content-Range": f"bytes */{total}"}, timeout=30)
        except requests.RequestException:
            return fallback
        if r.status_code == 308:
            return self._next_offset(r, 0)
        return fallback

    @staticmethod
    def _next_offset(resp, default):
        rng = resp.headers.get("Range")                        # e.g. "bytes=0-8388607"
        if rng and "-" in rng:
            return int(rng.rsplit("-", 1)[1]) + 1
        return 0

    def set_thumbnail(self, access_token, video_id, file_path, content_type):
        with open(file_path, "rb") as fh:
            try:
                r = self.http.post(f"{self.c['YT_API_BASE']}/upload/youtube/v3/thumbnails/set", params={"videoId": video_id, "uploadType": "media"},
                                   data=fh, headers=self._auth(access_token, **{"Content-Type": content_type}), timeout=60)
            except requests.RequestException as e:
                raise _net(e)
        if r.status_code != 200:
            raise _classify(r)


class MockYouTube:
    """Demo mode: no network, no Google account. Clearly labelled in the UI; produces fake video ids."""
    mock = True

    def __init__(self, cfg=None):
        self.counter = 0

    def auth_url(self, state):
        return None

    def exchange_code(self, code):
        return {"access_token": "mock-access", "refresh_token": "mock-refresh", "expires_in": 3600, "scope": "mock"}

    def refresh(self, refresh_token):
        return {"access_token": "mock-access", "expires_in": 3600}

    def revoke(self, token):
        pass

    def channel_info(self, access_token):
        return {"id": "UC_DEMO_CHANNEL", "title": "Demo Channel (mock)"}

    def upload_video(self, access_token, file_path, meta, content_type="video/mp4"):
        self.counter += 1
        return f"MOCK{abs(hash((meta['title'], self.counter))) % 10**8:08d}"

    def set_thumbnail(self, access_token, video_id, file_path, content_type):
        pass


def make_youtube(cfg):
    return LiveYouTube(cfg) if cfg["YOUTUBE_MODE"] == "live" else MockYouTube(cfg)
