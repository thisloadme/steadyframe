"""Two-pass camera motion correction for recorded video."""

import json
import os
import subprocess
import tempfile
from fractions import Fraction

RESOLUTIONS = {"source", "uhd"}
MODES = {
    "auto": (8, 0.6, 2),
    "light": (4, 0.25, 1),
    "balanced": (7, 0.5, 1),
    "strong": (10, 1.0, 2),
}
# Fit the display aspect ratio into landscape or portrait UHD with square pixels.
UHD_SCALE = (
    "scale=w='max(2,2*floor(min(if(gte(dar,1),3840,2160),"
    "if(gte(dar,1),2160,3840)*dar)/2))':"
    "h='max(2,2*floor(min(if(gte(dar,1),2160,3840),"
    "if(gte(dar,1),3840,2160)/dar)/2))':flags=lanczos,setsar=1"
)
INPUT_OPTIONS = [
    "-protocol_whitelist", "file",
    "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm",
    "-threads", "4",
]


class VideoError(Exception):
    """A processing error that can be shown to the user."""


def probe(source, folder):
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", *INPUT_OPTIONS, "-select_streams", "V:0",
             "-show_entries", "stream=avg_frame_rate,duration:format=duration",
             "-of", "json", source],
            cwd=folder, capture_output=True, check=True, timeout=30,
        )
        metadata = json.loads(result.stdout)
        stream = metadata["streams"][0]
    except (subprocess.SubprocessError, ValueError, KeyError, IndexError) as exc:
        raise VideoError("This file has no readable video. Choose an MP4, MOV, WebM, or MKV video.") from exc

    try:
        fps = float(Fraction(stream.get("avg_frame_rate", "0/0")))
    except (ValueError, ZeroDivisionError):
        fps = 30

    for value in (stream.get("duration"), metadata.get("format", {}).get("duration")):
        try:
            duration = float(value)
            if 0 < duration < float("inf"):
                return fps or 30, duration
        except (TypeError, ValueError):
            continue
    return fps or 30, None


def run_pass(args, folder, update):
    env = {**os.environ, "OMP_NUM_THREADS": "4"}
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
             "-filter_threads", "2", "-progress", "pipe:1", *args],
            cwd=folder, env=env, stdout=subprocess.PIPE, stderr=errors, text=True,
        ) as process:
            for line in process.stdout:
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.lstrip("-").isdigit():
                    update(int(value) / 1_000_000)
            if process.wait():
                errors.seek(max(0, errors.tell() - 4096))
                print(errors.read().decode(errors="replace").strip(), flush=True)
                raise VideoError("FFmpeg could not finish this video. Try a different file or a shorter clip.")


def stabilize(folder, resolution, mode, report):
    source = "source.video"
    report("Reading video", 0)
    fps, duration = probe(source, folder)
    shakiness, window, zoom = MODES[mode]
    smoothing = max(1, min(120, round(fps * window)))
    zoomspeed = min(5, 15 / fps)
    video_input = [*INPUT_OPTIONS, "-i", source, "-map", "0:V:0"]
    # Feed both passes the same pixel format and orientation.
    prepare = "format=yuv420p"
    detect = f"{prepare},vidstabdetect=shakiness={shakiness}:accuracy=12:result=motion.trf"
    resize = UHD_SCALE if resolution == "uhd" else "pad=ceil(iw/2)*2:ceil(ih/2)*2"
    correct = (
        f"{prepare},vidstabtransform=input=motion.trf:relative=1:smoothing={smoothing}:"
        f"optzoom={zoom}:zoomspeed={zoomspeed:.4f}:crop=black:interpol=bicubic,{resize}"
    )

    def pass_progress(label, start, end):
        report(label, start if duration else None)

        def update(seconds):
            if duration:
                fraction = max(0, min(0.99, seconds / duration))
                report(label, int(start + (end - start) * fraction))

        return update

    run_pass(
        [*video_input, "-an", "-vf", detect, "-f", "null", "-"],
        folder, pass_progress("Analyzing camera motion", 0, 45),
    )
    run_pass(
        [*video_input, "-map", "0:a:0?", "-vf", correct, "-fps_mode", "passthrough",
         "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-threads:v", "4",
         "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
         "-map_metadata", "-1", "-map_chapters", "-1", "stabilized.mp4"],
        folder, pass_progress(
            "Reframing and encoding" if mode == "auto" else "Stabilizing and encoding", 45, 100
        ),
    )
