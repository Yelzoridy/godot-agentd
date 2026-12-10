"""Record the screen and produce a GIF + MP4.

Used to capture the Godot editor while an agent drives a real project. Frames are grabbed with
mss, the GIF is assembled with Pillow, and the MP4 with the ffmpeg that imageio-ffmpeg ships.

    python tools/capture.py --seconds 30 --fps 12 --out demo
    python tools/capture.py --seconds 30 --fps 12 --out demo --frames-only

Writes <out>.gif and <out>.mp4.
"""
import argparse
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import mss
from PIL import Image


def capture(seconds, fps, monitor, scale):
    frames = []
    interval = 1.0 / fps
    deadline = time.perf_counter() + seconds
    with mss.MSS() as sct:
        mon = sct.monitors[monitor]
        while time.perf_counter() < deadline:
            t0 = time.perf_counter()
            shot = sct.grab(mon)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            if scale != 1.0:
                img = img.resize((int(img.width * scale), int(img.height * scale)),
                                 Image.Resampling.LANCZOS)
            frames.append(img)
            sleep = interval - (time.perf_counter() - t0)
            if sleep > 0:
                time.sleep(sleep)
    return frames


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--fps", type=int, default=12)
    ap.add_argument("--monitor", type=int, default=1)
    ap.add_argument("--scale", type=float, default=0.6, help="downscale factor for the GIF")
    ap.add_argument("--out", default="demo")
    ap.add_argument("--frames-only", action="store_true")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    print(f"recording {args.seconds:.0f}s at {args.fps} fps ...", flush=True)
    frames = capture(args.seconds, args.fps, args.monitor, args.scale)
    print(f"captured {len(frames)} frames at {frames[0].size}", flush=True)

    if args.frames_only:
        raw = Path(str(out) + ".frames")
        shutil.rmtree(raw, ignore_errors=True)
        raw.mkdir(parents=True)
        for i, f in enumerate(frames):
            f.save(raw / f"{i:05d}.png")
        print(f"frames in {raw}")
        return 0

    gif = out.with_suffix(".gif")
    frames[0].save(gif, save_all=True, append_images=frames[1:], optimize=True,
                   duration=int(1000 / args.fps), loop=0)
    print(f"gif  {gif}  {gif.stat().st_size / 1024 / 1024:.1f} MB")

    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        tmp = Path(tempfile.mkdtemp())
        for i, f in enumerate(frames):
            f.save(tmp / f"{i:05d}.png")
        mp4 = out.with_suffix(".mp4")
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-framerate", str(args.fps),
                        "-i", str(tmp / "%05d.png"), "-vf",
                        "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-pix_fmt", "yuv420p", str(mp4)],
                       check=True)
        print(f"mp4  {mp4}  {mp4.stat().st_size / 1024 / 1024:.1f} MB")
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception as exc:
        print(f"mp4 skipped: {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
