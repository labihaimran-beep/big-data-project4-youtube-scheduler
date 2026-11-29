# Google / YouTube setup (live mode)
1. Google Cloud Console -> create a project.
2. **APIs & Services -> Library -> YouTube Data API v3 -> Enable.**
3. **OAuth consent screen**: user type *External*; app name, support email; add scopes
   `.../auth/youtube.upload` and `.../auth/youtube.readonly`; add your Google account(s) as **Test users**.
4. **Credentials -> Create credentials -> OAuth client ID -> Web application.** Authorised redirect URI must match `OAUTH_REDIRECT_URI` exactly,
   e.g. `http://localhost:5000/youtube/callback` (development) or `https://your-domain/youtube/callback` (production).
5. Put the client id/secret in `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`, set `YOUTUBE_MODE=live`, restart, then use **YouTube -> Connect**.

## Limits that matter for an automation project (check Google's current documentation, these change)
- **Testing status:** for an External app left in "Testing", refresh tokens expire after **7 days**; the app then shows "authorisation expired - reconnect".
  For a long-running system publish the consent screen to "In production" (users see an "unverified app" warning) or complete verification.
- **Unverified API projects:** videos uploaded through `videos.insert` by API projects created after 28 July 2020 are restricted to **private**
  until the project passes Google's API compliance audit. Private uploads still prove the pipeline works; public publishing needs the audit.
- **Quota:** default 10,000 units/day; one upload costs about 1,600 units, so about 6 uploads/day. Extra quota requires an application to Google.
  The app warns when more than 6 uploads are scheduled for one day, and retries quota failures 6 hours later.
- **Thumbnails:** `thumbnails.set` needs a verified YouTube channel (phone verification); a failure never blocks the video, it is logged.
- Revoking access: YouTube page in the app, or myaccount.google.com/permissions.
