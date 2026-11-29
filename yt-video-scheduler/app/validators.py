"""Input validation: file sniffing by magic bytes (never trust the extension or browser MIME), text limits, local time -> UTC."""
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
VIDEO_TYPES = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm"}
THUMB_TYPES = ("image/jpeg", "image/png")
THUMB_MAX_BYTES = 2 * 1024 * 1024               # YouTube's thumbnail limit
VISIBILITIES = ("private", "unlisted", "public")


def sniff(path):
    """Return a MIME type from the first bytes of the file, or None if it is not an allowed image/video."""
    with open(path, "rb") as f:
        h = f.read(16)
    if h[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if h[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        return "image/webp"
    if h[4:8] == b"ftyp":
        return "video/quicktime" if h[8:12] == b"qt  " else "video/mp4"
    if h[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    return None


def clean_text(s, maxlen, field, required=False):
    s = (s or "").replace("\r\n", "\n").strip()
    if required and not s:
        raise ValueError(f"{field} is required.")
    if len(s) > maxlen:
        raise ValueError(f"{field} must be at most {maxlen} characters.")
    if any(ord(c) < 32 and c not in "\n\t" for c in s):
        raise ValueError(f"{field} contains invalid characters.")
    return s


def validate_post_fields(form):
    """YouTube rules: title <=100 chars, description <=5000 bytes, tags <=500 chars in total, no angle brackets."""
    title = clean_text(form.get("title"), 100, "Title", required=True)
    desc = clean_text(form.get("description"), 5000, "Description")
    for name, v in (("Title", title), ("Description", desc)):
        if "<" in v or ">" in v:
            raise ValueError(f"{name} cannot contain < or > (YouTube rejects them).")
    if len(desc.encode()) > 5000:
        raise ValueError("Description is longer than 5000 bytes.")
    tags = [t.strip() for t in (form.get("tags") or "").split(",") if t.strip()]
    if any(len(t) > 100 for t in tags) or len(",".join(tags)) > 500:
        raise ValueError("Tags are too long (500 characters in total, 100 each).")
    vis = form.get("visibility", "private")
    if vis not in VISIBILITIES:
        raise ValueError("Visibility must be private, unlisted or public.")
    return {"title": title, "description": desc, "tags": ", ".join(tags), "visibility": vis,
            "made_for_kids": 1 if form.get("made_for_kids") == "yes" else 0}


def valid_tz(name):
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return False


def local_to_utc(date_s, time_s, tz_name):
    """'2026-12-01', '18:30', 'Asia/Karachi' -> aware UTC datetime. Rejects non-existent local times (DST gaps)."""
    try:
        naive = datetime.strptime(f"{date_s} {time_s}", "%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        raise ValueError("Choose a valid date and time.")
    tz = ZoneInfo(tz_name)
    local = naive.replace(tzinfo=tz)
    utc = local.astimezone(ZoneInfo("UTC"))
    if utc.astimezone(tz).replace(tzinfo=None) != naive:
        raise ValueError("That local time does not exist (clock change). Pick another time.")
    return utc


def utc_to_local(dt, tz_name):
    return dt.astimezone(ZoneInfo(tz_name))
