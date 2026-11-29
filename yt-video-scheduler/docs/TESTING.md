# Testing
`pytest -q` runs 77 tests in about 12 s with no network.

| File | What it proves |
|---|---|
| `test_core.py` | SigV4 presigned URL equals the **AWS documentation example signature**; token encryption; password rules; open-redirect guard; magic-byte sniffing; YouTube field rules; time-zone and DST conversion |
| `test_clients.py` | `LiveYouTube` and `R2Storage` against **local fake Google and S3 servers**: OAuth code/refresh, error classification, chunked resumable upload incl. resume after 503, thumbnail, signed S3 PUT/GET/HEAD/DELETE |
| `test_scheduler.py` | publishes due posts only, exactly once (incl. 4 racing threads), back-off, quota delay, max attempts, auth failure -> reconnect, crash recovery, thumbnail failure tolerated, per-user channels |
| `test_web.py` | registration/login/lockout, CSRF, security headers, upload validation, **user isolation (404 on every other-user id)**, scheduling in the user's time zone, edit/unschedule/delete/retry rules, dashboard counts, OAuth state check, encrypted tokens |

Also done once by hand: a real server process with the background thread published a scheduled post at its scheduled minute (mock YouTube).
Mutation checks: removing the owner check, the atomic-claim condition or the CSRF check each makes tests fail.

## Not proven (needs your credentials and network)
Real Google consent, real `videos.insert`, real R2 endpoint, browser rendering/JS of the pages, behaviour under production HTTPS/proxy,
and Google's policy effects (private-only uploads, 7-day test tokens, quota).
