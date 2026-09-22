#!/usr/bin/env python3
"""Render a supplementary teaching video from a script.json.

    python scripts/render.py --script work/script.json --out output/answer.mp4

The script is the ONLY input. This program makes no teaching decisions: it
turns each scene's narration into speech (TTS), draws each scene's visual
(PIL), stamps the mandatory "AI 生成教學示範" badge, assembles everything with
ffmpeg, and checks the final length is within 30-90 seconds.

Exit codes: 0 ok, 1 usage/IO error, 2 script invalid, 3 duration out of range.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# Windows consoles default to a legacy codepage; keep our messages printable.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
W, H = 1280, 720
FPS = 30
BADGE_TEXT = "AI 生成教學示範｜非原講者本人"
MIN_SEC, MAX_SEC = 30.0, 90.0
PAUSE_SEC = 0.35  # silence appended after each scene's narration
CHARS_PER_SEC = 3.9  # measured: zh-TW edge-tts, characters incl. punctuation, per second
MAX_LINE_CHARS = 22
# Character budget for the narration (incl. punctuation). Upper bound has a
# safety margin so that a script passing --check never fails the final 90 s test.
MIN_CHARS = int(MIN_SEC * CHARS_PER_SEC * 1.10)   # ≈128
MAX_CHARS = int(MAX_SEC * CHARS_PER_SEC * 0.93)   # ≈326
RENDER_MODES = ("slides", "board", "cards")
DEFAULT_VOICE = "zh-TW-HsiaoChenNeural"

# Glyphs the bundled font lacks, mapped to ones it has.
SYMBOL_MAP = str.maketrans({"✗": "×", "✘": "×", "✔": "✓", "✕": "×", "❌": "×", "✅": "✓",
                            "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
                            "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9",
                            "⁴": "^4", "⁵": "^5", "⁶": "^6", "⁷": "^7", "⁸": "^8", "⁹": "^9", "⁰": "^0"})

THEMES = {
    # 投影片講解：白底、標題色條、條列
    "slides": dict(bg="#FFFFFF", fg="#1F2933", accent="#1E6FD9", muted="#5B6770", band="#EAF2FD"),
    # 電子黑板手寫：深綠黑板、粉筆白、逐行出現
    "board": dict(bg="#1E3A2F", fg="#F5F1E6", accent="#FFD166", muted="#BFD8C6", band="#274A3C"),
    # 動畫角色劇／插畫圖卡：暖色底、大字、少行
    "cards": dict(bg="#FFF6E5", fg="#2B2118", accent="#E8590C", muted="#7A6A58", band="#FFE8C2"),
}


# --------------------------------------------------------------------------- tools
def ffmpeg_path() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        sys.exit("ffmpeg not found. Install ffmpeg, or: pip install imageio-ffmpeg")


def find_task_dir() -> Path:
    """Directory that contains input/ (the TA's working directory). Looked up in
    cwd, its parents, then next to the repo. Falls back to cwd."""
    here = Path.cwd().resolve()
    for base in [here, *here.parents, ROOT.parent, ROOT]:
        if (base / "input" / "case_input.json").exists():
            return base
    return here


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def media_duration(ff: str, path: Path) -> float:
    out = run([ff, "-hide_banner", "-i", str(path)]).stderr
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", out)
    if not m:
        raise RuntimeError(f"cannot read duration of {path}")
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])


def load_font(size: int, weight: str = "Regular") -> ImageFont.FreeTypeFont:
    candidates = [
        ROOT / "assets" / "fonts" / "NotoSansTC-VF.ttf",
        Path("C:/Windows/Fonts/msjh.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    ]
    for p in candidates:
        if p.exists():
            font = ImageFont.truetype(str(p), size)
            try:
                font.set_variation_by_name(weight)
            except Exception:
                pass
            return font
    sys.exit("No CJK font found. Expected assets/fonts/NotoSansTC-VF.ttf in the repo.")


# --------------------------------------------------------------------------- script validation
def validate(script: dict, check_length: bool = True) -> list[str]:
    errs: list[str] = []
    if script.get("render_mode") not in RENDER_MODES:
        errs.append(f"render_mode must be one of {RENDER_MODES}")
    scenes = script.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        return errs + ["scenes must be a non-empty list"]
    if len(scenes) > 10:
        errs.append("more than 10 scenes is too many for a 30-90 s video")
    for i, s in enumerate(scenes):
        tag = f"scenes[{i}]"
        narr = s.get("narration")
        if not isinstance(narr, str) or len(narr.strip()) < 5:
            errs.append(f"{tag}.narration missing or too short")
        vis = s.get("visual")
        if not isinstance(vis, dict):
            errs.append(f"{tag}.visual must be an object")
            continue
        if not vis.get("heading"):
            errs.append(f"{tag}.visual.heading is required")
        lines = vis.get("lines", [])
        if not isinstance(lines, list) or len(lines) > 6:
            errs.append(f"{tag}.visual.lines must be a list of at most 6 strings")
        for ln in lines:
            if not isinstance(ln, str):
                errs.append(f"{tag}.visual.lines entries must be strings")
            elif len(ln) > MAX_LINE_CHARS:
                errs.append(f"{tag}.visual.lines entry too long (>{MAX_LINE_CHARS} chars): {ln[:20]}…")
    if not check_length:
        return errs
    total_chars = sum(len(s.get("narration", "")) for s in scenes)
    est = total_chars / CHARS_PER_SEC + PAUSE_SEC * len(scenes)
    if total_chars < MIN_CHARS:
        errs.append(f"narration is only {total_chars} chars incl. punctuation (~{est:.0f}s of speech); "
                    f"write {MIN_CHARS}-{MAX_CHARS} chars in total, ideally 200-300")
    if total_chars > MAX_CHARS:
        errs.append(f"narration is {total_chars} chars incl. punctuation (~{est:.0f}s of speech); "
                    f"write {MIN_CHARS}-{MAX_CHARS} chars in total, ideally 200-300")
    return errs


# --------------------------------------------------------------------------- drawing
def wrap_cjk(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
    lines, cur = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(cur); cur = ""; continue
        if draw.textlength(cur + ch, font=font) > max_w and cur:
            lines.append(cur); cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def draw_badge(img: Image.Image) -> None:
    d = ImageDraw.Draw(img, "RGBA")
    f = load_font(22, "Medium")
    tw = d.textlength(BADGE_TEXT, font=f)
    pad = 12
    x1, y1 = W - 24, 20
    x0, y0 = x1 - tw - 2 * pad, y1
    d.rounded_rectangle([x0, y0, x1, y1 + 40], radius=8, fill=(0, 0, 0, 150))
    d.text((x0 + pad, y0 + 7), BADGE_TEXT, font=f, fill=(255, 255, 255, 255))


def draw_scene(mode: str, title: str, vis: dict, visible_lines: int, out: Path) -> None:
    t = THEMES[mode]
    title = title.translate(SYMBOL_MAP)
    vis = {**vis,
           "heading": str(vis.get("heading", "")).translate(SYMBOL_MAP),
           "lines": [str(x).translate(SYMBOL_MAP) for x in vis.get("lines", [])],
           "note": str(vis["note"]).translate(SYMBOL_MAP) if vis.get("note") else None}
    img = Image.new("RGB", (W, H), t["bg"])
    d = ImageDraw.Draw(img)
    margin = 80

    # header band + small course title
    if mode == "slides":
        d.rectangle([0, 0, W, 96], fill=t["band"])
        d.rectangle([0, 96, W, 102], fill=t["accent"])
    f_small = load_font(24, "Regular")
    d.text((margin, 34), title, font=f_small, fill=t["muted"])

    # heading
    f_head = load_font(56 if mode != "cards" else 62, "Bold")
    y = 140
    for ln in wrap_cjk(d, vis["heading"], f_head, W - 2 * margin):
        d.text((margin, y), ln, font=f_head, fill=t["accent"] if mode != "slides" else t["fg"])
        y += 76
    y += 24

    # body lines: all lines are laid out (to keep positions stable across the
    # board's progressive reveal) but only the first `visible_lines` are drawn.
    all_lines = vis.get("lines", [])
    weight = "Regular" if mode != "board" else "Medium"
    base_size = 42 if mode != "cards" else 48
    bottom_limit = H - 84 - 24 if vis.get("note") else H - 40
    size = base_size
    while True:  # shrink the body font until everything fits above the note band
        f_body = load_font(size, weight)
        line_h = int(size * 1.55)
        layout = []  # (text, y)
        yy = y
        for idx, ln in enumerate(all_lines):
            wrapped = wrap_cjk(d, ln, f_body, W - 2 * margin - 40)
            for k, w in enumerate(wrapped):
                prefix = "" if k else ("‧ " if mode == "slides" else "")
                layout.append((idx, prefix + w, yy))
                yy += line_h
            yy += 6
        if yy <= bottom_limit or size <= 28:
            break
        size -= 2
    for idx, text, yy in layout:
        if idx < visible_lines:
            d.text((margin + 20, yy), text, font=f_body, fill=t["fg"])

    # bottom note
    note = vis.get("note")
    if note:
        f_note = load_font(30, "Regular")
        d.rectangle([0, H - 84, W, H], fill=t["band"])
        d.text((margin, H - 62), note, font=f_note, fill=t["muted"] if mode != "board" else t["accent"])

    draw_badge(img)
    img.save(out)


# --------------------------------------------------------------------------- TTS
async def _tts(text: str, voice: str, out: Path) -> None:
    import edge_tts  # type: ignore
    await edge_tts.Communicate(text, voice).save(str(out))


def synthesize(text: str, voice: str, out: Path) -> None:
    last: Exception | None = None
    for _ in range(3):
        try:
            asyncio.run(_tts(text, voice, out))
            if out.exists() and out.stat().st_size > 1000:
                return
        except Exception as e:  # network hiccups are common; retry
            last = e
    raise RuntimeError(f"TTS failed for scene text starting '{text[:20]}': {last}")


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", default=None, help="path to script.json (default: <task dir>/work/script.json)")
    ap.add_argument("--out", default=None, help="default: <task dir>/output/answer.mp4")
    ap.add_argument("--work", default=None, help="scratch dir for frames/audio (default: <task dir>/work)")
    ap.add_argument("--check", action="store_true", help="validate script only")
    ap.add_argument("--frames-only", action="store_true", help="draw frames, skip TTS/video")
    args = ap.parse_args()
    task = find_task_dir()
    args.script = args.script or str(task / "work" / "script.json")
    args.out = args.out or str(task / "output" / "answer.mp4")
    args.work = args.work or str(task / "work")
    if not Path(args.script).exists():
        print(f"script not found: {args.script}")
        return 1

    script = json.loads(Path(args.script).read_text(encoding="utf-8"))
    errs = validate(script, check_length=not args.frames_only)
    if errs:
        print("script.json is invalid:\n  - " + "\n  - ".join(errs))
        return 2
    print(f"script ok: {len(script['scenes'])} scenes, mode={script['render_mode']}")
    if args.check:
        return 0

    ff = ffmpeg_path()
    mode = script["render_mode"]
    title = script.get("title", "")
    voice = script.get("voice") or DEFAULT_VOICE
    work = Path(args.work)
    (work / "frames").mkdir(parents=True, exist_ok=True)
    (work / "audio").mkdir(parents=True, exist_ok=True)

    frame_list: list[tuple[Path, float]] = []  # (png, seconds)
    audio_list: list[Path] = []
    scene_report = []

    for i, sc in enumerate(script["scenes"]):
        sid = sc.get("id") or f"s{i+1}"
        vis = sc["visual"]
        n_lines = len(vis.get("lines", []))
        # board mode reveals lines one by one across the narration
        steps = list(range(1, n_lines + 1)) if (mode == "board" and n_lines) else [n_lines]
        pngs = []
        for k, visible in enumerate(steps):
            p = work / "frames" / f"{sid}_{k:02d}.png"
            draw_scene(mode, title, vis, visible, p)
            pngs.append(p)

        if args.frames_only:
            continue

        mp3 = work / "audio" / f"{sid}.mp3"
        wav = work / "audio" / f"{sid}.wav"
        synthesize(sc["narration"], voice, mp3)
        r = run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(mp3),
                 "-af", f"apad=pad_dur={PAUSE_SEC}", "-ar", "24000", "-ac", "1", str(wav)])
        if r.returncode:
            print(r.stderr); return 1
        dur = media_duration(ff, wav)
        audio_list.append(wav)

        # split scene time across its frames, weighted by line length
        if len(pngs) == 1:
            weights = [1.0]
        else:
            lens = [max(1, len(vis["lines"][j])) for j in range(len(pngs))]
            weights = [x / sum(lens) for x in lens]
        for p, wgt in zip(pngs, weights):
            frame_list.append((p, dur * wgt))
        scene_report.append({"id": sid, "seconds": round(dur, 2), "chars": len(sc["narration"])})
        print(f"  {sid}: {dur:5.2f}s  {len(sc['narration'])} chars")

    if args.frames_only:
        print(f"frames written to {work/'frames'}")
        return 0

    # concat lists
    fl = work / "frames.txt"
    with fl.open("w", encoding="utf-8") as f:
        for p, secs in frame_list:
            f.write(f"file '{p.resolve().as_posix()}'\nduration {secs:.3f}\n")
        f.write(f"file '{frame_list[-1][0].resolve().as_posix()}'\n")  # concat demuxer quirk
    al = work / "audio.txt"
    with al.open("w", encoding="utf-8") as f:
        for p in audio_list:
            f.write(f"file '{p.resolve().as_posix()}'\n")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    r = run([ff, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "concat", "-safe", "0", "-i", str(fl),
             "-f", "concat", "-safe", "0", "-i", str(al),
             "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-r", str(FPS), "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(out)])
    if r.returncode:
        print(r.stderr); return 1

    total = media_duration(ff, out)
    report = {"output": str(out), "script": str(Path(args.script)), "case_id": script.get("case_id"),
              "title": title, "voice": voice, "seconds": round(total, 2), "render_mode": mode,
              "scenes": scene_report, "badge": BADGE_TEXT}
    (out.parent / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {out}  ({total:.1f} s)")

    if total < MIN_SEC:
        print(f"TOO SHORT: {total:.1f}s < {MIN_SEC:.0f}s. Add about {int((MIN_SEC-total)*CHARS_PER_SEC)+10} characters of narration and re-render.")
        return 3
    if total > MAX_SEC:
        print(f"TOO LONG: {total:.1f}s > {MAX_SEC:.0f}s. Cut about {int((total-MAX_SEC)*CHARS_PER_SEC)+10} characters of narration and re-render.")
        return 3
    print("duration within 30-90 s: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
