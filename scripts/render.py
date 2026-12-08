#!/usr/bin/env python3
"""Render a supplementary teaching video from a script.json.

    python scripts/render.py                      # reads <task>/work/script.json
    python scripts/render.py --check              # validate only, no TTS
    python scripts/render.py --script my.json --out out.mp4

The script is the ONLY input. This program makes no teaching decisions: it
turns each scene's narration into speech (TTS), draws each scene's visual
(PIL), stamps the mandatory "AI 生成教學示範" badge, assembles everything with
ffmpeg, and makes sure the final length is within 30-90 seconds (speeding the
voice up slightly or adding a closing pause when needed).

Exit codes: 0 ok, 1 usage/IO error, 2 script invalid, 3 duration cannot be fixed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import shutil
import subprocess
import sys
import unicodedata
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
BADGE_TEXT = "AI 生成教學示範，非原講者本人"
MIN_SEC, MAX_SEC = 30.0, 90.0
TARGET_MAX = 86.0          # aim below the hard limit when speeding up
PAUSE_SEC = 0.35           # silence appended after each scene's narration
RENDER_MODES = ("slides", "board", "cards")
DEFAULT_VOICE = "zh-TW-HsiaoChenNeural"
MAX_RATE_PCT = 30          # never speed TTS up more than this
# Speech budget in *weighted* characters (CJK=1, latin/digit=0.5, space=0).
# Measured zh-TW edge-tts varies 3.3-4.5 weighted chars/s depending on the text
# (numbers and short clauses read slower), so the estimate is only a guide;
# the fitting loop below measures real durations.
WCHARS_PER_SEC = 3.8
MIN_WCHARS = 120           # below this we only warn (a closing pause fixes it)
MAX_WCHARS = 350           # above this even +30% speed may not fit 90 s at the slow end
MAX_LINE_W = 22            # weighted chars per visual line

# Glyphs the bundled font lacks, mapped to ones it has.
SYMBOL_MAP = str.maketrans({"✗": "×", "✘": "×", "✔": "✓", "✕": "×", "❌": "×", "✅": "✓",
                            "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
                            "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9",
                            "⁵": "^5", "⁶": "^6", "⁷": "^7", "⁸": "^8", "⁹": "^9", "⁰": "^0",
                            "⁺": "+", "⁻": "-", "₊": "+", "₋": "-", "⇌": "⇒", "⇄": "⇒"})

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


def wchars(text: str) -> float:
    """Weighted length: CJK/fullwidth = 1, other visible chars = 0.5, spaces = 0."""
    n = 0.0
    for ch in text:
        if ch.isspace():
            continue
        n += 1.0 if unicodedata.east_asian_width(ch) in ("W", "F") else 0.5
    return n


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
def validate(script: dict) -> tuple[list[str], list[str]]:
    """Returns (errors, warnings)."""
    errs: list[str] = []
    warns: list[str] = []
    if script.get("render_mode") not in RENDER_MODES:
        errs.append(f"render_mode must be one of {RENDER_MODES}")
    scenes = script.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        return errs + ["scenes must be a non-empty list"], warns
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
            continue
        for ln in lines:
            if not isinstance(ln, str):
                errs.append(f"{tag}.visual.lines entries must be strings")
            elif wchars(ln) > MAX_LINE_W:
                errs.append(f"{tag}.visual.lines entry too wide ({wchars(ln):.0f} > {MAX_LINE_W} weighted chars): {ln[:20]}…")
        if vis.get("note") and wchars(str(vis["note"])) > 34:
            warns.append(f"{tag}.visual.note is long; it may be cut at the right edge")
    total = sum(wchars(s.get("narration", "")) for s in scenes if isinstance(s.get("narration"), str))
    est = total / WCHARS_PER_SEC + PAUSE_SEC * len(scenes)
    if total > MAX_WCHARS:
        errs.append(f"narration too long: {total:.0f} weighted chars (~{est:.0f}s). Cut to ≤ {MAX_WCHARS} (ideally 240-320).")
    elif total > 320:
        warns.append(f"narration is {total:.0f} weighted chars (~{est:.0f}s): the voice may be sped up to fit 90 s. 240-320 is safer.")
    elif total < MIN_WCHARS:
        warns.append(f"narration short: {total:.0f} weighted chars (~{est:.0f}s); a closing pause will pad to 30 s, but 240-320 is better teaching.")
    return errs, warns


def print_budget(script: dict) -> None:
    scenes = script.get("scenes", [])
    total = 0.0
    for i, s in enumerate(scenes):
        n = wchars(s.get("narration", ""))
        total += n
        print(f"  {s.get('id', f's{i+1}'):>4}: {n:5.1f} weighted chars  (~{n / WCHARS_PER_SEC + PAUSE_SEC:4.1f}s)")
    print(f"  total {total:.0f} weighted chars ≈ {total / WCHARS_PER_SEC + PAUSE_SEC * len(scenes):.0f}s "
          f"(rough guide only; target 30-90 s; ideal 240-320 chars)")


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

    if mode == "slides":
        d.rectangle([0, 0, W, 96], fill=t["band"])
        d.rectangle([0, 96, W, 102], fill=t["accent"])
    f_small = load_font(24, "Regular")
    d.text((margin, 34), title, font=f_small, fill=t["muted"])

    f_head = load_font(56 if mode != "cards" else 62, "Bold")
    y = 140
    for ln in wrap_cjk(d, vis["heading"], f_head, W - 2 * margin):
        d.text((margin, y), ln, font=f_head, fill=t["accent"] if mode != "slides" else t["fg"])
        y += 76
    y += 24

    # body lines: all lines are laid out (to keep positions stable across the
    # board's progressive reveal) but only the first `visible_lines` are drawn.
    all_lines = vis["lines"]
    weight = "Regular" if mode != "board" else "Medium"
    base_size = 42 if mode != "cards" else (56 if len(all_lines) <= 3 else 48)
    bottom_limit = H - 84 - 24 if vis.get("note") else H - 40
    size = base_size
    while True:  # shrink the body font until everything fits above the note band
        f_body = load_font(size, weight)
        line_h = int(size * 1.55)
        layout = []
        yy = y
        for idx, ln in enumerate(all_lines):
            wrapped = wrap_cjk(d, ln, f_body, W - 2 * margin - 40)
            for k, w in enumerate(wrapped):
                # slides get a bullet, except on continuation lines the author indented
                prefix = "" if (k or ln[:1].isspace() or mode != "slides") else "‧ "
                layout.append((idx, prefix + w, yy))
                yy += line_h
            yy += 6
        if yy <= bottom_limit or size <= 28:
            break
        size -= 2
    # cards: centre the block vertically in the free space so short cards don't look empty
    shift = 0
    if mode == "cards" and layout:
        block_end = layout[-1][2] + line_h
        shift = max(0, (bottom_limit - block_end) // 2 - 20)
    for idx, text, yy in layout:
        if idx < visible_lines:
            d.text((margin + 20, yy + shift), text, font=f_body, fill=t["fg"])

    if vis.get("note"):
        f_note = load_font(30, "Regular")
        d.rectangle([0, H - 84, W, H], fill=t["band"])
        d.text((margin, H - 62), vis["note"], font=f_note, fill=t["muted"] if mode != "board" else t["accent"])

    draw_badge(img)
    img.save(out)


# --------------------------------------------------------------------------- TTS
async def _tts(text: str, voice: str, rate: str, out: Path) -> None:
    import edge_tts  # type: ignore
    await edge_tts.Communicate(text, voice, rate=rate).save(str(out))


def synthesize(text: str, voice: str, rate: str, out: Path) -> None:
    last: Exception | None = None
    for _ in range(3):
        try:
            asyncio.run(_tts(text, voice, rate, out))
            if out.exists() and out.stat().st_size > 1000:
                return
        except Exception as e:  # network hiccups are common; retry
            last = e
    raise RuntimeError(f"TTS failed for scene text starting '{text[:20]}': {last}")


def synth_all(ff: str, scenes: list[dict], voice: str, rate_pct: int, audio_dir: Path,
              tail_pad: float = 0.0) -> list[tuple[Path, float]]:
    """Synthesize every scene at the given speed. Returns [(wav, seconds)]."""
    rate = f"{rate_pct:+d}%"
    out = []
    for i, sc in enumerate(scenes):
        sid = sc.get("id") or f"s{i+1}"
        mp3 = audio_dir / f"{sid}.mp3"
        wav = audio_dir / f"{sid}.wav"
        synthesize(sc["narration"], voice, rate, mp3)
        pad = PAUSE_SEC + (tail_pad if i == len(scenes) - 1 else 0.0)
        r = run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(mp3),
                 "-af", f"apad=pad_dur={pad:.2f}", "-ar", "24000", "-ac", "1", str(wav)])
        if r.returncode:
            raise RuntimeError(r.stderr)
        out.append((wav, media_duration(ff, wav)))
    return out


# --------------------------------------------------------------------------- voice cloning (optional layer)
def try_clone(task: Path, script_path: Path, work: Path, timeout: int) -> list[dict] | None:
    """Run scripts/voice.py in a subprocess. Returns clip metadata or None (then caller falls back)."""
    video = task / "input" / "prefix.mp4"
    if not video.exists():
        print("[voice] input/prefix.mp4 not found; using edge-tts")
        return None
    out_dir = work / "audio_clone"
    cmd = [sys.executable, str(ROOT / "scripts" / "voice.py"), "--video", str(video),
           "--script", str(script_path), "--out-dir", str(out_dir)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"[voice] cloning exceeded {timeout}s; using edge-tts. If the model was still downloading, "
              "run `voice.py --prefetch` once and render again.")
        return None
    for line in (r.stdout or "").splitlines():
        if line.startswith("[voice]"):
            print("  " + line)
    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()[-3:]
        print("[voice] cloning failed; using edge-tts" + (": " + " | ".join(tail) if tail else ""))
        return None
    meta = json.loads((out_dir / "ref.json").read_text(encoding="utf-8"))
    return meta


def fit_clone(ff: str, clips: list[dict], audio_dir: Path) -> tuple[list[tuple[Path, float]], float, float]:
    """Normalise cloned clips to 24 kHz mono with scene pauses; speed up (<=1.3x) or pad to 30-90 s."""
    raw = []
    for c in clips:
        raw.append((Path(c["wav"]), media_duration(ff, Path(c["wav"]))))
    total = sum(d for _, d in raw) + PAUSE_SEC * len(raw)
    tempo = 1.0
    if total > MAX_SEC:
        tempo = min(1.3, total / TARGET_MAX)
    tail_pad = (MIN_SEC - total) + 1.0 if total / tempo < MIN_SEC else 0.0
    out = []
    for i, (src, _) in enumerate(raw):
        wav = audio_dir / f"{clips[i]['id']}.wav"
        pad = PAUSE_SEC + (tail_pad if i == len(raw) - 1 else 0.0)
        af = (f"atempo={tempo:.3f}," if tempo != 1.0 else "") + f"apad=pad_dur={pad:.2f}"
        r = run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-af", af,
                 "-ar", "24000", "-ac", "1", str(wav)])
        if r.returncode:
            raise RuntimeError(r.stderr)
        out.append((wav, media_duration(ff, wav)))
    return out, tempo, tail_pad


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", default=None, help="path to script.json (default: <task dir>/work/script.json)")
    ap.add_argument("--out", default=None, help="default: <task dir>/output/answer.mp4")
    ap.add_argument("--work", default=None, help="scratch dir for frames/audio (default: <task dir>/work)")
    ap.add_argument("--check", action="store_true", help="validate script only")
    ap.add_argument("--frames-only", action="store_true", help="draw frames, skip TTS/video")
    ap.add_argument("--voice", choices=("auto", "clone", "edge"), default="auto",
                    help="auto: clone the teacher's voice when a CUDA GPU + packages exist, else edge-tts")
    ap.add_argument("--clone-timeout", type=int, default=480, help="seconds before giving up on cloning (capped by the time left when setup.py was used)")
    ap.add_argument("--no-motion", action="store_true", help="v2 scripts: skip Remotion, use the Pillow fallback")
    ap.add_argument("--motion-timeout", type=int, default=900, help="v2 scripts: seconds before giving up on Remotion")
    ap.add_argument("--preview", type=float, nargs="*", default=None,
                    help="v2 scripts: only render stills into work/preview/ (fast check). No seconds = one still per "
                         "scene, taken after everything in that scene has appeared")
    args = ap.parse_args()
    task = find_task_dir()
    args.script = args.script or str(task / "work" / "script.json")
    args.out = args.out or str(task / "output" / "answer.mp4")
    args.work = args.work or str(task / "work")
    if not Path(args.script).exists():
        print(f"script not found: {args.script}")
        return 1

    script = json.loads(Path(args.script).read_text(encoding="utf-8"))
    from lesson import is_v2, run_v2  # beat-level storyboard (current format)
    if is_v2(script):
        return run_v2(script, args, task)
    errs, warns = validate(script)
    print(f"script: {args.script}")
    print_budget(script)
    for w in warns:
        print(f"  warning: {w}")
    if errs:
        print("script.json is invalid:\n  - " + "\n  - ".join(errs))
        return 2
    print(f"script ok: {len(script['scenes'])} scenes, mode={script['render_mode']}")
    if args.check:
        return 0

    ff = ffmpeg_path()
    print(f"ffmpeg: {ff}")
    mode = script["render_mode"]
    title = script.get("title", "")
    voice = script.get("voice") or DEFAULT_VOICE
    scenes = script["scenes"]
    work = Path(args.work)
    (work / "frames").mkdir(parents=True, exist_ok=True)
    (work / "audio").mkdir(parents=True, exist_ok=True)

    # 1) frames
    scene_pngs: list[list[Path]] = []
    for i, sc in enumerate(scenes):
        sid = sc.get("id") or f"s{i+1}"
        vis = sc["visual"]
        n_lines = len(vis.get("lines", []))
        steps = list(range(1, n_lines + 1)) if (mode == "board" and n_lines) else [n_lines]
        pngs = []
        for k, visible in enumerate(steps):
            p = work / "frames" / f"{sid}_{k:02d}.png"
            draw_scene(mode, title, vis, visible, p)
            pngs.append(p)
        scene_pngs.append(pngs)
    if args.frames_only:
        print(f"frames written to {work/'frames'}")
        return 0

    # 2) speech: cloned teacher voice when possible, else edge-tts with automatic length fitting
    rate_pct, tail_pad = 0, 0.0
    tts_engine, clone_meta, tempo = "edge-tts", None, 1.0
    audio = None
    if args.voice in ("auto", "clone"):
        print(f"voice={args.voice}: trying to clone the teacher's voice (timeout {args.clone_timeout}s)")
        clone_meta = try_clone(task, Path(args.script), work, args.clone_timeout)
        if clone_meta:
            audio, tempo, tail_pad = fit_clone(ff, clone_meta["clips"], work / "audio")
            tts_engine = "qwen3-tts-clone"
            total = sum(d for _, d in audio)
            print(f"  cloned speech total {total:.1f}s" + (f" (tempo x{tempo:.2f})" if tempo != 1.0 else "")
                  + (f" closing pause={tail_pad:.1f}s" if tail_pad else ""))
            if total > MAX_SEC:
                print(f"TOO LONG: {total:.1f}s even at x1.3 speed. Cut about "
                      f"{int((total - TARGET_MAX) * WCHARS_PER_SEC) + 10} characters of narration and re-render.")
                return 3
    for attempt in range(3):
        if audio is not None:
            break
        print(f"TTS voice={voice} rate={rate_pct:+d}%" + (f" closing pause={tail_pad:.1f}s" if tail_pad else ""))
        audio = synth_all(ff, scenes, voice, rate_pct, work / "audio", tail_pad)
        total = sum(d for _, d in audio)
        print(f"  speech total {total:.1f}s")
        if total > MAX_SEC:
            need = math.ceil((total / TARGET_MAX - 1) * 100)
            new_rate = rate_pct + max(need, 3)
            if new_rate > MAX_RATE_PCT:
                print(f"TOO LONG: {total:.1f}s even at {rate_pct:+d}% speed. Cut about "
                      f"{int((total - TARGET_MAX) * WCHARS_PER_SEC) + 10} characters of narration and re-render.")
                return 3
            rate_pct = new_rate
            continue
        if total < MIN_SEC:
            tail_pad = (MIN_SEC - total) + 1.0   # hold the last frame a little longer
            continue
        break
    else:
        print("could not fit the duration after 3 attempts")
        return 3

    # 3) assemble
    frame_list: list[tuple[Path, float]] = []
    scene_report = []
    for sc, pngs, (wav, dur) in zip(scenes, scene_pngs, audio):
        if len(pngs) == 1:
            weights = [1.0]
        else:
            lens = [max(1, len(sc["visual"]["lines"][j])) for j in range(len(pngs))]
            weights = [x / sum(lens) for x in lens]
        for p, wgt in zip(pngs, weights):
            frame_list.append((p, dur * wgt))
        scene_report.append({"id": sc.get("id"), "seconds": round(dur, 2), "chars": len(sc["narration"])})

    fl = work / "frames.txt"
    with fl.open("w", encoding="utf-8") as f:
        for p, secs in frame_list:
            f.write(f"file '{p.resolve().as_posix()}'\nduration {secs:.3f}\n")
        f.write(f"file '{frame_list[-1][0].resolve().as_posix()}'\n")  # concat demuxer quirk
    al = work / "audio.txt"
    with al.open("w", encoding="utf-8") as f:
        for wav, _ in audio:
            f.write(f"file '{wav.resolve().as_posix()}'\n")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    r = run([ff, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "concat", "-safe", "0", "-i", str(fl),
             "-f", "concat", "-safe", "0", "-i", str(al),
             "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-r", str(FPS), "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "160k",
             # cut exactly at the end of the narration: the repeated last image in
             # frames.txt would otherwise leave a silent tail of several seconds
             "-t", f"{total:.3f}", "-movflags", "+faststart", str(out)])
    if r.returncode:
        print(r.stderr); return 1

    total = media_duration(ff, out)
    report = {"output": str(out), "script": str(Path(args.script)), "case_id": script.get("case_id"),
              "title": title, "tts": tts_engine,
              "voice": (clone_meta["model"] if clone_meta else voice),
              "voice_ref": ({"start_s": clone_meta["ref"]["start_s"], "seconds": clone_meta["ref"]["seconds"],
                             "ref_text": clone_meta["ref_text"]} if clone_meta else None),
              "tts_rate": (f"x{tempo:.2f}" if clone_meta else f"{rate_pct:+d}%"), "closing_pause_s": round(tail_pad, 2),
              "seconds": round(total, 2), "render_mode": mode, "scenes": scene_report, "badge": BADGE_TEXT}
    (out.parent / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {out}  ({total:.1f} s)")
    if not (MIN_SEC <= total <= MAX_SEC):
        print(f"duration {total:.1f}s is outside 30-90 s; please report this as a renderer bug")
        return 3
    print("duration within 30-90 s: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
