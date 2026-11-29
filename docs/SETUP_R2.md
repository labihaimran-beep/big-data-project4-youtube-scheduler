# Cloudflare R2 setup
1. Cloudflare dashboard -> R2 -> create a bucket (e.g. `product-videos`). Keep it **private** (no public access); the app issues short-lived signed links for previews.
2. R2 -> *Manage API tokens* -> create a token with **Object Read & Write** limited to that bucket. Note the Access Key ID and Secret.
3. Your Account ID is on the R2 overview page; the S3 endpoint is `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`.
4. Set `STORAGE_BACKEND=r2`, `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`.
Notes: the free tier (about 10 GB storage, no egress fees at the time of writing - check current pricing) is enough for a course project.
Uploads go browser -> Flask (validated, size-limited) -> R2; previews are served by redirecting the browser to a 10-minute signed URL.
The app signs requests itself (AWS Signature V4, region `auto`) so it needs no AWS SDK.
