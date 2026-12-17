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

- Input: MP4, MOV, WebM, and MKV, up to 2 GiB. Browser support for the original preview depends on its codec and container.
- Output: 8-bit H.264 MP4 with the first audio track encoded as AAC when available.
- **Auto Reframe** is the default. It adjusts the crop as the camera moves to reduce the borders from stabilization. Select **Light**, **Balanced**, or **Strong** to use a fixed stabilizer strength. Only one mode applies to each export.
- **Original size** keeps the input dimensions, rounded up to even pixels when needed. **UHD (4K)** scales the video to fit within 3840 × 2160 in landscape or 2160 × 3840 in portrait and keeps its display aspect ratio. Upscaling increases the pixel count of smaller sources.
- The server runs on loopback and processes one video at a time. Temporary source files are removed after each job. Results are kept for two hours or until the server stops.
- Large movements can require a visible crop. Existing motion blur and rolling-shutter distortion can remain. Export targets normal playback compatibility and has no HDR preservation path.
