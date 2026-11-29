"""Tiny local HTTP servers that imitate the parts of Google/YouTube and S3/R2 that the app talks to."""
import json, re, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs


class _Srv(ThreadingHTTPServer):
    daemon_threads = True


def start(handler_cls, state):
    srv = _Srv(("127.0.0.1", 0), handler_cls); srv.state = state
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class GoogleHandler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, code, body=None, headers=None):
        raw = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

    def _body(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def do_POST(self):
        s, u = self.server.state, urlparse(self.path); s["log"].append(("POST", u.path))
        body = self._body()
        if u.path == "/token":
            f = parse_qs(body.decode())
            if f["grant_type"][0] == "authorization_code":
                if f["code"][0] == "good": return self._send(200, {"access_token": "AT", "refresh_token": "RT", "expires_in": 3600, "scope": "x"})
                if f["code"][0] == "norefresh": return self._send(200, {"access_token": "AT", "expires_in": 3600})
                return self._send(400, {"error": "invalid_grant", "error_description": "bad code"})
            if f["refresh_token"][0] == "revoked": return self._send(400, {"error": "invalid_grant", "error_description": "Token revoked"})
            return self._send(200, {"access_token": "AT-new", "expires_in": 3600})
        if u.path == "/upload/youtube/v3/videos":
            s["auth"] = self.headers.get("Authorization"); s["init"] = json.loads(body); s["total"] = int(self.headers["X-Upload-Content-Length"])
            s["received"] = b""
            if s.get("init_status"): return self._send(s["init_status"], {"error": {"errors": [{"reason": s.get("init_reason", "")}], "message": "nope"}})
            return self._send(200, headers={"Location": f"{self.server_base}/session/1"})
        if u.path == "/upload/youtube/v3/thumbnails/set":
            s["thumb"] = (parse_qs(u.query)["videoId"][0], len(body))
            return self._send(s.get("thumb_status", 200), {} if s.get("thumb_status", 200) == 200 else {"error": {"errors": [{"reason": "forbidden"}], "message": "verify account"}})
        self._send(404, {})

    def do_GET(self):
        s = self.server.state
        if urlparse(self.path).path == "/youtube/v3/channels":
            if self.headers.get("Authorization") != "Bearer AT": return self._send(401, {"error": {"errors": [{"reason": "authError"}], "message": "x"}})
            return self._send(200, {"items": s.get("channels", [{"id": "UC9", "snippet": {"title": "Shop"}}])})
        self._send(404, {})

    def do_PUT(self):
        s = self.server.state; body = self._body(); cr = self.headers["Content-Range"]
        s["puts"] = s.get("puts", 0) + 1; s["log"].append(("PUT", cr))
        script = s.get("put_script", [])
        if script and not cr.startswith("bytes */"):
            code = script.pop(0)
            if code: return self._send(code, {"error": {"errors": [{"reason": "backendError"}], "message": "x"}})
        if cr.startswith("bytes */"):
            n = len(s["received"])
            return self._send(308, headers={"Range": f"bytes=0-{n - 1}"} if n else {})
        a, b = map(int, re.match(r"bytes (\d+)-(\d+)/", cr).groups())
        assert a == len(s["received"]), f"gap in upload: got offset {a}, have {len(s['received'])}"
        s["received"] += body
        if b + 1 == s["total"]: return self._send(200, {"id": "YTID123"})
        self._send(308, headers={"Range": f"bytes=0-{b}"})


def google():
    class H(GoogleHandler): pass
    state = {"log": []}
    srv, base = start(H, state); H.server_base = base
    return srv, base, state


class S3Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _chk(self):
        a = self.headers.get("Authorization", "")
        ok = a.startswith("AWS4-HMAC-SHA256 Credential=AK/") and "Signature=" in a and self.headers.get("x-amz-date")
        if not ok: self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers()
        return ok

    def do_PUT(self):
        n = int(self.headers.get("Content-Length") or 0); data = self.rfile.read(n)
        if not self._chk(): return
        self.server.state["objects"][self.path] = (data, self.headers.get("Content-Type"))
        self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()

    def do_GET(self):
        if not self._chk(): return
        o = self.server.state["objects"].get(self.path)
        if not o: self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Length", str(len(o[0]))); self.end_headers(); self.wfile.write(o[0])

    def do_HEAD(self):
        if not self._chk(): return
        self.send_response(200 if self.path in self.server.state["objects"] else 404); self.send_header("Content-Length", "0"); self.end_headers()

    def do_DELETE(self):
        if not self._chk(): return
        self.server.state["objects"].pop(self.path, None); self.send_response(204); self.send_header("Content-Length", "0"); self.end_headers()


def s3():
    state = {"objects": {}}
    srv, base = start(S3Handler, state)
    return srv, base, state
