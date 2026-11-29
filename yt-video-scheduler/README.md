# Product Video Scheduler & YouTube Publisher

Web app that lets a user register, organise product projects (images from several angles + product details), upload finished
promo videos (made with any external tool) to **Cloudflare R2**, connect a YouTube channel with **Google OAuth 2.0**, and have
videos **published automatically at a chosen date and time** via the **YouTube Data API v3**. A dashboard shows scheduled,
pending, successful and failed posts with their YouTube links.

## Run it in 2 minutes (demo mode, no accounts needed)
```
pip install -r requirements.txt
python run.py                      # http://127.0.0.1:5000
```
Default is `YOUTUBE_MODE=mock` + local file storage: the whole flow works, but "YouTube" is simulated and a banner says so.
Register -> create a project -> upload images -> upload a video (MP4/MOV/WebM) -> Connect YouTube -> Schedule.
Scheduled posts are published by a background thread within ~15 s of their time.

## Go live
1. `docs/SETUP_GOOGLE.md` - create the OAuth client, enable YouTube Data API v3 (read the *limits* section first).
2. `docs/SETUP_R2.md` - bucket + API token (free tier).
3. Set `YOUTUBE_MODE=live`, `STORAGE_BACKEND=r2` and the keys from `.env.example`. See `docs/DEPLOYMENT.md` (HTTPS, one process, backups).

## Tests
`pytest -q` -> 77 tests, no network needed (local fake S3/Google servers). See `docs/TESTING.md` for what is and is not proven.

## Layout
`app/` Flask package: `storage.py` (local + R2 with hand-written SigV4), `youtube.py` (OAuth + resumable upload + mock), `scheduler.py`,
`views_*.py`, `templates/`. `tests/` pytest suite and fake servers. `docs/` guides and report figures.

## Important limits (read before relying on it)
- Google keeps videos uploaded by **unverified API projects private** until the project passes a compliance audit; in "Testing" mode refresh tokens expire after 7 days.
- A new project's YouTube quota (about 10,000 units/day, 1,600 per upload) allows roughly **6 uploads per day**.
- The live Google and R2 connections could not be exercised from the build sandbox; they are verified against local imitations and the AWS signature test vector only.
