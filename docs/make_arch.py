import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
fig, ax = plt.subplots(figsize=(8, 4.6)); ax.axis("off"); ax.set_xlim(0, 10); ax.set_ylim(0, 6)
def box(x, y, w, h, t, c="#e8f0f7"):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.04", fc=c, ec="#1f5f8b")); ax.text(x + w/2, y + h/2, t, ha="center", va="center", fontsize=9)
def arr(a, b, t=None, off=(0, 0.12)):
    ax.annotate("", xy=b, xytext=a, arrowprops=dict(arrowstyle="->", color="#444"))
    if t: ax.text((a[0]+b[0])/2 + off[0], (a[1]+b[1])/2 + off[1], t, fontsize=7.5, ha="center", color="#444")
box(0.2, 4.6, 2.2, 1, "User browser")
box(3.4, 4.6, 3.0, 1, "Flask web app\nlogin, projects, uploads, dashboard")
box(7.2, 4.6, 2.6, 1, "Google OAuth 2.0\nconnect a channel", "#e6f4ea")
box(6.9, 2.3, 2.9, 1, "Scheduler thread\nfinds posts that are due", "#fdf1dc")
box(0.2, 0.2, 2.8, 1, "SQLite database\nusers, posts, events", "#eef0f2")
box(3.6, 0.2, 2.8, 1, "Cloudflare R2\nimages and videos", "#eef0f2")
box(6.9, 0.2, 2.9, 1, "YouTube Data API v3\nvideo goes live on channel", "#e6f4ea")
arr((2.4, 5.1), (3.4, 5.1), "HTTPS"); arr((6.4, 5.1), (7.2, 5.1), "consent")
arr((3.9, 4.6), (1.8, 1.25)); arr((4.9, 4.6), (4.9, 1.25))
arr((6.9, 2.6), (6.0, 1.25)); arr((6.9, 2.45), (2.9, 1.2)); arr((8.3, 2.3), (8.3, 1.25), "resumable upload", (0.9, 0))
arr((8.5, 4.6), (8.5, 3.35), "tokens", (0.5, 0))
plt.tight_layout(); plt.savefig("docs/figures/arch.png", dpi=200)
