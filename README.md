# SteadyFrame

SteadyFrame is a browser-based video stabilization service. It estimates movement between frames, smooths the camera path, and crops the edges as needed. [FFmpeg stabilization filters](https://ffmpeg.org/ffmpeg-filters.html#vidstabdetect-1)

## Run locally

Install Python 3.10 or later, PostgreSQL, and an FFmpeg build with `ffprobe`, `libvidstab`, and `libx264` on your PATH. On Debian or Ubuntu, install `ffmpeg` with your package manager.

From the project directory, run:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export DATABASE_URL='postgresql://postgres:P%40ssw0rd123@localhost:5432/steadyframe'
python3 app.py
```

Create a dedicated UTF-8 PostgreSQL database and user with permission to create tables before starting the application. The server creates its schema on first startup. Set a private database URL in the service environment for production.

Open <http://127.0.0.1:8789>. Choose or drop a video, select **Auto Reframe** or a stabilizer strength, and choose an export resolution. Start processing, compare the previews, then select **Download MP4**. Use `python3 app.py --port 8790` to choose a different port.

## Input and output

- Input can be MP4, MOV, WebM, or MKV, up to 500 MB (500,000,000 bytes). Browser support for the original preview depends on its codec and container.
- Output: 8-bit H.264 MP4 with the first audio track encoded as AAC when available.
- **Auto Reframe** is the default. It adjusts the crop as the camera moves to reduce the borders from stabilization. Select **Light**, **Balanced**, or **Strong** to use a fixed stabilizer strength. Only one mode applies to each export.
- **Original size** keeps the input dimensions, rounded up to even pixels when needed. **UHD (4K)** scales the video to fit within 3840 × 2160 in landscape or 2160 × 3840 in portrait and keeps its display aspect ratio. Upscaling increases the pixel count of smaller sources.
- The server runs on loopback and processes one video at a time. It removes the source and intermediate files at the end of processing. Temporary exports expire 24 hours after upload begins. Saved account exports persist across restarts until the owner deletes them. Startup cleans up interrupted renders and expired exports.
- Large movements can require a visible crop. Existing motion blur and rolling-shutter distortion can remain. Export targets normal playback compatibility and has no HDR preservation path.

## Public site

Start SteadyFrame with `python3 app.py --public-url https://steadyframe.example` and replace the example with the site's HTTPS origin. You can also set `STEADYFRAME_PUBLIC_URL`. Use an HTTPS reverse proxy that passes the public Host header, accepts 500 MB request bodies, and forwards requests to the loopback app server. If the proxy buffers uploads on disk or caches downloads, configure its file cleanup to follow the same retention period.

For guest quotas behind a reverse proxy, pass `--trust-proxy` only when the backend is reachable exclusively through that trusted proxy. The proxy must overwrite `X-Real-IP` with the verified client IP, for example `proxy_set_header X-Real-IP $remote_addr;` with Nginx. Never pass through a client-supplied value. Use one application instance per database and a persistent private video directory. PostgreSQL stores metadata and usage; FFmpeg output remains on disk.

The public origin supplies the canonical URLs, WebSite metadata, and the dynamically generated `/sitemap.xml`. The sitemap includes the app and `/privacy`, while `/robots.txt` excludes API and admin routes. Without a configured public origin, the sitemap is unavailable and canonical metadata is omitted. After deployment, open `https://your-domain/sitemap.xml` and `https://your-domain/robots.txt` to check their URLs, then verify the domain in Google Search Console and submit the sitemap. Replace `your-domain` with the actual domain.

Server files are in `$XDG_CACHE_HOME/steadyframe/<port>`, with `~/.cache` as the default cache location. Use a private cache directory that persists across restarts. The public privacy policy is at `/privacy`.

## Admin dashboard

Create an administrator with a password prompt.

```bash
python3 app.py --create-admin admin@example.com
```

Sign in from the home page and select Admin. The dashboard and admin API require an administrator account. The dashboard refreshes every 30 seconds and displays account totals, active Pro subscriptions, pending upgrades, usage metrics, and account plan controls.

Statistics persist in PostgreSQL. Existing `metrics.sqlite3` daily totals are imported once into the database when the app starts with the same cache directory. Daily totals use UTC. Page views count GET requests to the home page, including repeat visits and bots. Download requests can include retries or partial requests.

## Accounts and plans

| Plan | Price | Video allowance |
| --- | --- | --- |
| Guest | Free | One completed video per IP address |
| Free | Rp0 | Five completed videos per UTC calendar month |
| Pro | Rp59,000/month | Unlimited video allowance |

In-progress jobs reserve allowance. Failed or interrupted uploads and renders release the allowance. Deleting an export does not restore allowance. Signed-in users can choose temporary or saved exports before processing, download from My videos, and manually delete account exports.

Pro is currently fulfilled manually. The pricing section records an upgrade request and opens WhatsApp at `https://wa.me/6282227486067` with a payment inquiry and the account email. After payment confirmation, an administrator activates or extends Pro by one month. Pending users can reopen WhatsApp to follow up. Plan access returns to Free automatically at expiry. There is no integrated payment checkout or automated renewal yet. Email verification and password recovery are also not implemented.
