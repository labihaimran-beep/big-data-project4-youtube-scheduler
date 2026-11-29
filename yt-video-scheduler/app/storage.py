"""File storage: LocalStorage (development) and R2Storage (Cloudflare R2 via the S3 API, AWS Signature V4).

Only dependencies: requests + the standard library. Objects are streamed from/to disk, never held in memory.
"""
import hashlib
import hmac
import shutil
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests


class StorageError(Exception):
    pass


# ---------------------------------------------------------------- SigV4 ----
def _q(s):
    return quote(str(s), safe="-_.~")


def _canonical_path(path):
    return quote(path, safe="/-_.~") or "/"


def _hmac(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def _signing_key(secret, datestamp, region, service="s3"):
    k = _hmac(("AWS4" + secret).encode(), datestamp)
    return _hmac(_hmac(_hmac(k, region), service), "aws4_request")


def presign_url(method, host, path, access_key, secret_key, region, expires, now, scheme="https", query=None, service="s3"):
    """Query-string (presigned) SigV4. Verified against the worked example in the AWS S3 documentation."""
    amz_date, datestamp = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    scope = f"{datestamp}/{region}/{service}/aws4_request"
    params = dict(query or {})
    params.update({"X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": f"{access_key}/{scope}",
                   "X-Amz-Date": amz_date, "X-Amz-Expires": str(int(expires)), "X-Amz-SignedHeaders": "host"})
    cq = "&".join(f"{_q(k)}={_q(v)}" for k, v in sorted(params.items()))
    canonical = "\n".join([method, _canonical_path(path), cq, f"host:{host}\n", "host", "UNSIGNED-PAYLOAD"])
    sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    sig = hmac.new(_signing_key(secret_key, datestamp, region, service), sts.encode(), hashlib.sha256).hexdigest()
    return f"{scheme}://{host}{_canonical_path(path)}?{cq}&X-Amz-Signature={sig}"


def sign_headers(method, host, path, access_key, secret_key, region, now, payload_hash="UNSIGNED-PAYLOAD", extra=None, service="s3"):
    """Header-based SigV4 for direct API calls (PUT/DELETE/HEAD). Returns the headers to send."""
    amz_date, datestamp = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    scope = f"{datestamp}/{region}/{service}/aws4_request"
    h = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    h.update({k.lower(): str(v).strip() for k, v in (extra or {}).items()})
    names = sorted(h)
    canonical = "\n".join([method, _canonical_path(path), "", "".join(f"{n}:{h[n]}\n" for n in names), ";".join(names), payload_hash])
    sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    sig = hmac.new(_signing_key(secret_key, datestamp, region, service), sts.encode(), hashlib.sha256).hexdigest()
    h["authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={';'.join(names)}, Signature={sig}"
    h.pop("host")                      # requests sets Host itself
    return h


# --------------------------------------------------------------- backends --
class LocalStorage:
    name = "local"

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key):
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise StorageError("Invalid storage key")
        return p

    def save(self, key, src_path, content_type):
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_path, p)

    def download(self, key, dest_path):
        p = self._path(key)
        if not p.exists():
            raise StorageError("File not found in storage")
        shutil.copyfile(p, dest_path)

    def delete(self, key):
        self._path(key).unlink(missing_ok=True)

    def exists(self, key):
        return self._path(key).exists()

    def local_path(self, key):
        return self._path(key)

    def presigned_url(self, key, expires=600, filename=None, content_type=None):
        return None                    # served through an authenticated Flask route


class R2Storage:
    name = "r2"
    REGION = "auto"

    def __init__(self, account_id, access_key, secret_key, bucket, endpoint="", session=None):
        if not (access_key and secret_key and bucket and (account_id or endpoint)):
            raise StorageError("R2 is not configured (R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET)")
        ep = endpoint or f"https://{account_id}.r2.cloudflarestorage.com"
        u = urlsplit(ep)
        self.scheme, self.host, self.bucket = u.scheme, u.netloc, bucket
        self.ak, self.sk, self.http = access_key, secret_key, session or requests.Session()

    def _path(self, key):
        return f"/{self.bucket}/{key}"

    def _url(self, key):
        return f"{self.scheme}://{self.host}{_canonical_path(self._path(key))}"

    def _call(self, method, key, **kw):
        extra = kw.pop("extra", {})
        h = sign_headers(method, self.host, self._path(key), self.ak, self.sk, self.REGION, datetime.now(timezone.utc), extra=extra)
        h.update(extra)
        try:
            return self.http.request(method, self._url(key), headers=h, timeout=(10, 300), **kw)
        except requests.RequestException as e:
            raise StorageError(f"R2 request failed: {e.__class__.__name__}") from e

    def save(self, key, src_path, content_type):
        size = Path(src_path).stat().st_size
        with open(src_path, "rb") as fh:
            r = self._call("PUT", key, data=fh, extra={"Content-Type": content_type, "Content-Length": str(size)})
        if r.status_code not in (200, 201):
            raise StorageError(f"R2 upload failed (HTTP {r.status_code})")

    def download(self, key, dest_path):
        h = sign_headers("GET", self.host, self._path(key), self.ak, self.sk, self.REGION, datetime.now(timezone.utc))
        try:
            with self.http.get(self._url(key), headers=h, stream=True, timeout=(10, 300)) as r:
                if r.status_code != 200:
                    raise StorageError(f"R2 download failed (HTTP {r.status_code})")
                with open(dest_path, "wb") as out:
                    for chunk in r.iter_content(1024 * 1024):
                        out.write(chunk)
        except requests.RequestException as e:
            raise StorageError(f"R2 request failed: {e.__class__.__name__}") from e

    def delete(self, key):
        r = self._call("DELETE", key)
        if r.status_code not in (200, 204, 404):
            raise StorageError(f"R2 delete failed (HTTP {r.status_code})")

    def exists(self, key):
        return self._call("HEAD", key).status_code == 200

    def local_path(self, key):
        return None

    def presigned_url(self, key, expires=600, filename=None, content_type=None):
        q = {}
        if filename:
            q["response-content-disposition"] = 'inline; filename="%s"' % filename.replace('"', "")
        if content_type:
            q["response-content-type"] = content_type
        return presign_url("GET", self.host, self._path(key), self.ak, self.sk, self.REGION, expires, datetime.now(timezone.utc), self.scheme, q)


def make_storage(cfg):
    if cfg["STORAGE_BACKEND"] == "r2":
        return R2Storage(cfg["R2_ACCOUNT_ID"], cfg["R2_ACCESS_KEY_ID"], cfg["R2_SECRET_ACCESS_KEY"], cfg["R2_BUCKET"], cfg["R2_ENDPOINT"])
    if cfg["STORAGE_BACKEND"] == "local":
        return LocalStorage(cfg["LOCAL_STORAGE_DIR"])
    raise StorageError("STORAGE_BACKEND must be 'local' or 'r2'")
