# SteadyFrame

SteadyFrame is a local browser app that reduces camera shake in recorded video. It estimates movement between frames, smooths the camera path, and crops the edges as needed. [FFmpeg stabilization filters](https://ffmpeg.org/ffmpeg-filters.html#vidstabdetect-1)

## Run locally

Install Python 3.9 or later and an FFmpeg build with `ffprobe`, `libvidstab`, and `libx264` on your PATH. On Debian or Ubuntu, install `ffmpeg` with your package manager.

From the project directory, run:

```bash
python3 app.py
```

Open <http://127.0.0.1:8789>. Choose or drop a video, select **Auto Reframe** or a stabilizer strength, and choose an export resolution. Start processing, compare the previews, then select **Download MP4**. Use `python3 app.py --port 8790` to choose a different port.

## Input and output

- Input can be MP4, MOV, WebM, or MKV, up to 500 MB (500,000,000 bytes). Browser support for the original preview depends on its codec and container.
- Output: 8-bit H.264 MP4 with the first audio track encoded as AAC when available.
- **Auto Reframe** is the default. It adjusts the crop as the camera moves to reduce the borders from stabilization. Select **Light**, **Balanced**, or **Strong** to use a fixed stabilizer strength. Only one mode applies to each export.
- **Original size** keeps the input dimensions, rounded up to even pixels when needed. **UHD (4K)** scales the video to fit within 3840 × 2160 in landscape or 2160 × 3840 in portrait and keeps its display aspect ratio. Upscaling increases the pixel count of smaller sources.
- The server runs on loopback and processes one video at a time. It removes the source and intermediate files at the end of processing. All jobs expire 24 hours after the upload starts. The next startup removes any job files still in the instance's cache after a restart.
- Large movements can require a visible crop. Existing motion blur and rolling-shutter distortion can remain. Export targets normal playback compatibility and has no HDR preservation path.

## Public site

Start SteadyFrame with `python3 app.py --public-url https://steadyframe.example` and replace the example with the site's HTTPS origin. You can also set `STEADYFRAME_PUBLIC_URL`. Use an HTTPS reverse proxy that passes the public Host header, accepts 500 MB request bodies, and forwards requests to the loopback app server. If the proxy buffers uploads on disk or caches downloads, configure its file cleanup to follow the same retention period.

The public origin supplies the canonical URLs, WebSite metadata, and `/sitemap.xml`. The sitemap includes the app and `/privacy`, while `/robots.txt` excludes job routes. Submit the public sitemap through the site's search console after deployment.

Server files are in `$XDG_CACHE_HOME/steadyframe/<port>`, with `~/.cache` as the default cache location. Use a private cache directory that persists across restarts. The public privacy policy is at `/privacy`.

## Admin dashboard

Open `/admin` directly, for example <http://127.0.0.1:8789/admin>. The dashboard and `/api/admin/metrics` are available without authentication and expose aggregate counts only. The dashboard refreshes every 30 seconds.

Statistics start when the updated server runs and persist across restarts in `metrics.sqlite3` in the instance cache directory. Daily totals use UTC. Page views count GET requests to the application home page, including repeat visits and bots. Processing results count completed render attempts, while download requests can include retries or partial requests. An interrupted server process may leave a started render without a terminal result.
