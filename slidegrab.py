#!/usr/bin/env python3
"""
slidegrab - YouTube lecture URL (or local video) -> clean slide PDF.

Idea: sample the video once per second at low resolution. A moment is "clean"
when nothing is moving (teacher still, no hand/pointer crossing the slide) for
several seconds in a row. Take one sharp frame from each clean stretch, drop
near-duplicates, and stitch the rest into a PDF in lecture order.

Usage:  python slidegrab.py "https://youtu.be/XXXX"  [-o lecture.pdf]
        python slidegrab.py my_video.mp4
"""
import argparse, os, shutil, subprocess, sys, tempfile
import numpy as np
from PIL import Image

AW, AH = 320, 180         # analysis resolution (small = fast, still sees text)
PIX_DELTA = 25            # gray-level change that counts as "this pixel moved"


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)


def download(url, workdir, height):
    out = os.path.join(workdir, "video.%(ext)s")
    fmt = f"bv*[height<={height}]/b[height<={height}]/bv*/b"
    cmd = [sys.executable, "-m", "yt_dlp"] if _has_module("yt_dlp") else ["yt-dlp"]
    cmd += ["-f", fmt, "--no-playlist", "-o", out, url]
    print("Downloading video (no audio needed)...")
    try:
        run(cmd)
    except FileNotFoundError:
        sys.exit("yt-dlp not found. Install it:  pip install -U yt-dlp")
    except subprocess.CalledProcessError:
        sys.exit("Download failed. Update yt-dlp (pip install -U yt-dlp) and "
                 "check the link is public and not age/region locked.")
    files = [f for f in os.listdir(workdir) if f.startswith("video.")]
    return os.path.join(workdir, files[0])


def _has_module(name):
    import importlib.util
    return importlib.util.find_spec(name) is not None


def read_samples(video, step):
    """Yield (time_sec, gray 90x160 uint8) every `step` seconds via ffmpeg pipe."""
    cmd = ["ffmpeg", "-v", "error", "-i", video, "-vf",
           f"fps=1/{step},scale={AW}:{AH}:flags=area,format=gray",
           "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    n = 0
    size = AW * AH
    while True:
        buf = p.stdout.read(size)
        if len(buf) < size:
            break
        yield n * step, np.frombuffer(buf, np.uint8).reshape(AH, AW).astype(np.int16)
        n += 1
    p.wait()


def changed(a, b):
    return float((np.abs(a - b) > PIX_DELTA).mean())


def find_slides(video, step, stable_secs, motion_thr, dup_thr, samples=None):
    if samples is None:
        samples = list(read_samples(video, step))
    if len(samples) < 2:
        sys.exit("Video too short or unreadable.")
    need = max(1, int(round(stable_secs / step)))
    # motion[i] = how much frame i differs from frame i-1
    motion = [1.0] + [changed(samples[i - 1][1], samples[i][1]) for i in range(1, len(samples))]

    picks, run_start = [], None
    for i in range(len(samples) + 1):
        calm = i < len(samples) and motion[i] <= motion_thr
        if calm and run_start is None:
            run_start = i
        elif not calm and run_start is not None:
            if i - run_start >= need:                      # long enough calm stretch
                seg = range(run_start, i)
                best = min(seg, key=lambda k: (motion[k], abs(k - (run_start + i) // 2)))
                picks.append(best)
            run_start = None

    kept = []                                              # drop near-duplicates
    for idx in picks:
        if kept and changed(samples[kept[-1]][1], samples[idx][1]) < dup_thr:
            continue
        # also compare with all kept (slide revisited / flicker)
        if any(changed(samples[k][1], samples[idx][1]) < dup_thr for k in kept):
            continue
        kept.append(idx)
    return [samples[k][0] for k in kept]


def storyboard_mode(url, height):
    """Get preview sprite sheets (tiny) + a direct stream URL. Nothing is saved."""
    import io, math, urllib.request
    try:
        from yt_dlp import YoutubeDL
    except ImportError:
        sys.exit("yt-dlp missing:  pip install -U yt-dlp")
    opts = {"quiet": True, "skip_download": True, "noplaylist": True,
            "format": f"bv*[height<={height}][protocol^=http]/bv*[protocol^=http]/b"}
    with YoutubeDL(opts) as y:
        info = y.extract_info(url, download=False)
    sbs = [f for f in info["formats"] if str(f.get("format_id", "")).startswith("sb")
           and f.get("fragments")]
    if not sbs:
        sys.exit("This video has no preview thumbnails. Re-run with --download.")
    sb = max(sbs, key=lambda f: f.get("width", 0))
    cols, rows, tw, th = sb["columns"], sb["rows"], sb["width"], sb["height"]
    per = cols * rows
    full = next((fr for fr in sb["fragments"] if fr["duration"]), sb["fragments"][0])["duration"]
    step = full / per
    print(f"Reading preview thumbnails ({tw}x{th}, one every {step:.1f}s)...")
    samples, clock = [], 0.0
    for fr in sb["fragments"]:
        sheet = Image.open(io.BytesIO(urllib.request.urlopen(fr["url"]).read())).convert("L")
        n = min(per, max(1, round(fr["duration"] / step)))
        for k in range(n):
            c, r = k % cols, k // cols
            thumb = sheet.crop((c * tw, r * th, (c + 1) * tw, (r + 1) * th))
            samples.append((clock + k * step, np.asarray(thumb, np.int16)))
        clock += fr["duration"]
    stream = info.get("url") or (info.get("requested_formats") or [{}])[0].get("url")
    headers = info.get("http_headers", {})
    return samples, step, stream, headers


def grab_stream_frame(stream, headers, t, path):
    """Pull ONE frame by HTTP range-seeking the stream (a few hundred KB, not the video)."""
    hdr = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
    run(["ffmpeg", "-v", "error", "-y", "-headers", hdr, "-ss", str(max(t, 0)),
         "-i", stream, "-frames:v", "1", "-q:v", "3", path], timeout=90)


def grab_frame(video, t, path):
    run(["ffmpeg", "-v", "error", "-y", "-ss", str(t), "-i", video,
         "-frames:v", "1", "-q:v", "3", path])


def fmt(t):
    t = int(t)
    return f"{t//3600:d}:{t%3600//60:02d}:{t%60:02d}"


def main():
    ap = argparse.ArgumentParser(description="Lecture video/URL -> slides PDF")
    ap.add_argument("source", help="YouTube URL or local video file")
    ap.add_argument("-o", "--output", default="slides.pdf")
    ap.add_argument("--step", type=float, default=1.0, help="sampling interval, sec")
    ap.add_argument("--stable", type=float, default=3.0,
                    help="seconds of stillness needed to count as a clean slide")
    ap.add_argument("--motion", type=float, default=0.004,
                    help="max fraction of pixels allowed to change between samples (raise if no slides found)")
    ap.add_argument("--dup", type=float, default=0.01,
                    help="below this difference two slides are treated as the same")
    ap.add_argument("--download", action="store_true",
                    help="download the whole video instead (more precise, uses more data)")
    ap.add_argument("--height", type=int, default=720, help="download quality cap")
    ap.add_argument("--max-width", type=int, default=1280, help="PDF image width cap")
    a = ap.parse_args()

    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found (Termux: pkg install ffmpeg).")

    with tempfile.TemporaryDirectory() as tmp:
        is_file = os.path.isfile(a.source)
        stream = headers = None
        if is_file or a.download:
            video = a.source if is_file else download(a.source, tmp, a.height)
            print("Scanning for clean slides...")
            times = find_slides(video, a.step, a.stable, a.motion, a.dup)
        else:
            samples, step, stream, headers = storyboard_mode(a.source, a.height)
            video = None
            times = find_slides(None, step, max(a.stable, step), a.motion, a.dup, samples)
        if not times:
            sys.exit("No clean slides found. Try --motion 0.01 --stable 2.")
        pages = []
        for n, t in enumerate(times, 1):
            p = os.path.join(tmp, f"s{n:03d}.jpg")
            if video:
                grab_frame(video, t, p)
            else:
                try:
                    grab_stream_frame(stream, headers, t, p)
                except Exception as e:
                    sys.exit(f"Couldn't fetch hi-res frame at {fmt(t)} ({e}). "
                             "Re-run with --download.")
            im = Image.open(p).convert("RGB")
            if im.width > a.max_width:
                im = im.resize((a.max_width, round(im.height * a.max_width / im.width)), Image.LANCZOS)
            pages.append(im)
            print(f"  slide {n:2d}  at {fmt(t)}")
        pages[0].save(a.output, save_all=True, append_images=pages[1:],
                      quality=80, optimize=True)
    print(f"\nDone: {len(pages)} slides -> {a.output} ({os.path.getsize(a.output)//1024} KB)")


if __name__ == "__main__":
    main()
