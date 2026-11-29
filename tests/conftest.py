import re
import pytest
from app import create_app
from app.youtube import YouTubeError

MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 2000
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 300
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 300


class FakeYT:
    """Scriptable YouTube stand-in for scheduler/web tests."""
    mock = False

    def __init__(self):
        self.uploads, self.thumbs, self.fail, self.refreshes = [], [], [], 0

    def auth_url(self, state): return "https://accounts.example/auth?state=" + state
    def exchange_code(self, code):
        if code == "bad": raise YouTubeError("bad code", "permanent")
        return {"access_token": "AT", "refresh_token": "RT", "expires_in": 3600, "scope": "s"}
    def refresh(self, rt): self.refreshes += 1; return {"access_token": "AT2", "expires_in": 3600}
    def revoke(self, t): self.revoked = t
    def channel_info(self, at): return {"id": "UC1", "title": "My Channel"}
    def upload_video(self, at, path, meta, ct="video/mp4"):
        if self.fail:
            raise self.fail.pop(0)
        self.uploads.append((at, meta, open(path, "rb").read()))
        return f"VID{len(self.uploads)}"
    def set_thumbnail(self, at, vid, path, ct): self.thumbs.append((vid, ct))


@pytest.fixture
def app(tmp_path):
    return create_app({"DATA_DIR": str(tmp_path), "DATABASE": str(tmp_path / "t.db"), "LOCAL_STORAGE_DIR": str(tmp_path / "files"), "TMP_DIR": str(tmp_path / "tmp"),
                       "TESTING": True, "SCHEDULER_ENABLED": False, "SECRET_KEY": "x" * 32, "MAX_VIDEO_MB": 2, "MAX_IMAGE_MB": 1, "YOUTUBE_MODE": "mock"}, yt=FakeYT())


class Client:
    def __init__(self, app):
        self.app, self.c = app, app.test_client()

    def token(self, path="/login"):
        html = self.c.get(path).get_data(as_text=True)
        m = re.search(r'name="csrf_token" value="([^"]+)"', html)
        return m.group(1)

    def post(self, path, data=None, page=None, **kw):
        d = dict(data or {})
        d["csrf_token"] = self.token(page or "/settings" if self.logged else "/login")
        return self.c.post(path, data=d, **kw)

    logged = False

    def register(self, email="a@example.com", pw="correct horse 9", tz="Asia/Karachi"):
        r = self.c.post("/register", data={"csrf_token": self.token("/register"), "email": email, "password": pw, "password2": pw, "tz": tz})
        self.logged = r.status_code == 302
        return r

    def get(self, *a, **k): return self.c.get(*a, **k)


@pytest.fixture
def user(app):
    c = Client(app); assert c.register().status_code == 302; return c


@pytest.fixture
def user2(app):
    c = Client(app); assert c.register("b@example.com").status_code == 302; return c


def make_project(c, name="Lawn Suit"):
    r = c.post("/projects", {"name": name, "product_name": "Suit", "description": "Soft cotton", "default_tags": "lawn, fashion"}, page="/projects")
    return int(r.headers["Location"].rstrip("/").rsplit("/", 1)[1])


def upload_video(c, pid=None, data=MP4, name="v.mp4"):
    import io
    r = c.post("/videos", {"file": (io.BytesIO(data), name), "project_id": pid or "", "label": "clip"}, page="/videos", content_type="multipart/form-data")
    return r


def upload_image(c, pid, data=JPG, name="front.jpg"):
    import io
    return c.post(f"/projects/{pid}/images", {"file": (io.BytesIO(data), name), "angle": "front"}, page=f"/projects/{pid}", content_type="multipart/form-data")
