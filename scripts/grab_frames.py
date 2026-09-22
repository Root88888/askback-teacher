#!/usr/bin/env python3
"""Grab a few still frames from input/prefix.mp4 so the agent can SEE the
original video's teaching form (handwritten board / slides / animation /
live experiment) and read what is on screen right before the question.

    python scripts/grab_frames.py                # -> work/frames_src/f_*.png
    python scripts/grab_frames.py --n 6 --video input/prefix.mp4 --out work/frames_src

Frames are taken evenly across the clip, plus one ~2 s before the end
(the moment the student asked).
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def ffmpeg_path() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        sys.exit("ffmpeg not found. Install ffmpeg, or: pip install imageio-ffmpeg")


def find_input_dir() -> Path:
    """The TA puts input/ in the working directory and clones this repo into a
    subdirectory, so look in cwd, then upwards, then next to the repo."""
    here = Path.cwd().resolve()
    repo = Path(__file__).resolve().parent.parent
    for base in [here, *here.parents, repo.parent, repo]:
        if (base / "input" / "case_input.json").exists():
            return base / "input"
    sys.exit("input/ not found (looked in the working directory, its parents, and next to the repo)")


def duration(ff: str, path: Path) -> float:
    out = subprocess.run([ff, "-hide_banner", "-i", str(path)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stderr
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", out)
    if not m:
        sys.exit(f"cannot read duration of {path}")
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=None, help="default: <input dir>/prefix.mp4")
    ap.add_argument("--out", default=None, help="default: <dir containing input/>/work/frames_src")
    ap.add_argument("--n", type=int, default=None,
                    help="evenly spaced frames; default 6 with subtitles, 12 without (+3 dense frames in the last minute)")
    args = ap.parse_args()

    inp = find_input_dir()
    video = Path(args.video) if args.video else inp / "prefix.mp4"
    if not video.exists():
        sys.exit(f"{video} not found")
    ff = ffmpeg_path()
    total = duration(ff, video)
    out = Path(args.out) if args.out else inp.parent / "work" / "frames_src"
    out.mkdir(parents=True, exist_ok=True)

    has_vtt = (inp / "prefix.vtt").exists()
    n = args.n or (6 if has_vtt else 12)
    times = [total * (i + 0.5) / n for i in range(n)]
    # the last minute is where the student got stuck: sample it more densely
    times += [max(0.0, total - s) for s in (45.0, 25.0, 10.0)]
    times.append(max(0.0, total - 2.0))
    times = sorted(set(round(t, 2) for t in times))
    for i, t in enumerate(times):
        p = out / f"f_{i:02d}_{int(t):04d}s.png"
        r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.2f}",
                            "-i", str(video), "-frames:v", "1", "-vf", "scale=960:-2", str(p)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode:
            print(r.stderr)
            return 1
        print(p)
    # contact sheet: every frame on one image, labelled with its timestamp
    try:
        from PIL import Image, ImageDraw
        pngs = sorted(out.glob("f_*.png"))
        cols = 4
        tw, th = 480, 270
        rows = (len(pngs) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * tw, rows * (th + 28)), "#202020")
        d = ImageDraw.Draw(sheet)
        for i, p in enumerate(pngs):
            im = Image.open(p).convert("RGB")
            im.thumbnail((tw, th))
            x, y = (i % cols) * tw, (i // cols) * (th + 28)
            sheet.paste(im, (x + (tw - im.width) // 2, y + 28))
            d.text((x + 8, y + 6), p.stem.split("_")[-1], fill="#FFFFFF")
        sheet.save(out / "contact.png")
        print(out / "contact.png")
    except Exception as e:  # the individual frames are still there
        print(f"(contact sheet skipped: {e})")
    print(f"clip length {total:.1f}s; subtitles {'present' if has_vtt else 'ABSENT'}; "
          f"last frame is ~2 s before the student's question")
    return 0


if __name__ == "__main__":
    sys.exit(main())
