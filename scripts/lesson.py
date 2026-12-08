#!/usr/bin/env python3
"""AskBack v2 renderer: beat-level lesson script -> word-synced animated video.

Called by scripts/render.py when work/script.json uses the v2 format (scenes with
"beats"). Pipeline:

  1. validate the script (references/script-format.md)
  2. synthesize every beat separately: cloned teacher voice (voice.py, GPU) or
     edge-tts; collect word timestamps for each beat
  3. fit the total length into 30-90 s (speed up / extend the outro)
  4. align timestamps to every character of the narration
  5. resolve each visual's "at" cue to an absolute time
  6. extract the requested still frames from input/prefix.mp4
  7. write props.json + narration.wav and render with Remotion (motion/)
  8. if Remotion is unavailable or fails: render the same timeline with Pillow

The program makes no teaching decisions; it only executes the storyboard.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import math
import os
import shutil
import subprocess
import sys
import time
import unicodedata
import wave
from pathlib import Path

from render import (BADGE_TEXT, MAX_SEC, MIN_SEC, ROOT, SYMBOL_MAP, TARGET_MAX, ffmpeg_path, load_font,
                    media_duration, run, wchars, wrap_cjk)

FPS = 30
W, H = 1920, 1080
SR = 24000
INTRO_SEC = 3.4
OUTRO_SEC = 2.6
GAP_BEAT = 0.22
GAP_SCENE = 0.55
STYLES = ("board", "slides", "cards")
ROLES = ("line", "key", "wrong", "right", "note")
SHAPES = ("circle", "box", "underline", "arrow", "strike")
PUNCT = set("，。！？；：、,.!?;:「」『』（）()…—～~ \"'“”‘’《》〈〉")
MAX_WCHARS_V2 = 330
WARN_WCHARS_V2 = 295
DEFAULT_VOICE = "zh-TW-HsiaoChenNeural"
# The TA allows 15 minutes per video. The clock here starts at setup.py, about 1-2 minutes in,
# so the budget counted from there is 13 minutes.
BUDGET_SEC = float(os.environ.get("ASKBACK_BUDGET_SEC", 780))
CLONE_RESERVE_SEC = 210  # after cloning: preview stills, the final render and the agent's check
_used_fallback_tts: set[str] = set()


# ============================================================================ validation
def is_v2(script: dict) -> bool:
    sc = script.get("scenes")
    return isinstance(sc, list) and bool(sc) and isinstance(sc[0], dict) and "beats" in sc[0]


def validate(script: dict, prefix_dur: float | None) -> tuple[list[str], list[str]]:
    errs, warns = [], []
    if script.get("style") not in STYLES:
        errs.append(f"style must be one of {STYLES}")
    bt = script.get("backdrop_t")
    if bt is not None and (not isinstance(bt, (int, float)) or bt < 0
                           or (prefix_dur is not None and bt > prefix_dur + 0.01)):
        errs.append(f"backdrop_t={bt} must be seconds inside prefix.mp4")
    scenes = script.get("scenes") or []
    if not (2 <= len(scenes) <= 7):
        errs.append(f"use 2-7 scenes (got {len(scenes)})")
    seen: set[str] = set()
    total = 0.0
    frames_used = 0
    for si, sc in enumerate(scenes):
        tag = f"scenes[{si}]"
        if not sc.get("heading"):
            errs.append(f"{tag}.heading is required")
        elif wchars(sc["heading"]) > 18:
            warns.append(f"{tag}.heading is long ({wchars(sc['heading']):.0f}); ≤ 14 reads best")
        beats = sc.get("beats") or []
        if not (1 <= len(beats) <= 6):
            errs.append(f"{tag} needs 1-6 beats")
        ids_here: dict[str, str] = {}
        n_text = n_frame = 0
        for bi, b in enumerate(beats):
            btag = f"{tag}.beats[{bi}]"
            say = b.get("say")
            if not isinstance(say, str) or len(say.strip()) < 2:
                errs.append(f"{btag}.say is required")
                continue
            total += wchars(say)
            for ph in b.get("emphasize") or []:
                if ph not in say:
                    warns.append(f"{btag}.emphasize '{ph}' not found in say; ignored")
            th = b.get("think")
            if th is not None and not (isinstance(th, (int, float)) and 1 <= th <= 5):
                errs.append(f"{btag}.think must be 1-5 seconds")
            for ii, it in enumerate(b.get("show") or []):
                itag = f"{btag}.show[{ii}]"
                typ = it.get("type")
                iid = it.get("id")
                if iid:
                    if iid in seen:
                        errs.append(f"{itag}.id '{iid}' is used twice")
                    seen.add(iid)
                    ids_here[iid] = typ
                at = it.get("at")
                if at and at not in say:
                    warns.append(f"{itag}.at '{at}' not found in this beat's say; shows at beat start")
                if typ == "text":
                    txt = it.get("text", "")
                    if not txt:
                        errs.append(f"{itag}.text is required")
                    elif wchars(txt) > 26:
                        errs.append(f"{itag}.text too long ({wchars(txt):.0f} > 26 weighted chars); split it")
                    if it.get("role", "line") not in ROLES:
                        errs.append(f"{itag}.role must be one of {ROLES}")
                    n_text += 1
                elif typ == "math":
                    if not it.get("tex"):
                        errs.append(f"{itag}.tex is required")
                    n_text += 1
                elif typ == "frame":
                    t = it.get("t")
                    if not isinstance(t, (int, float)):
                        errs.append(f"{itag}.t (seconds in prefix.mp4) is required")
                    elif prefix_dur is not None and not (0 <= t <= prefix_dur + 0.01):
                        errs.append(f"{itag}.t={t} is outside prefix.mp4 (0-{prefix_dur:.1f}s)")
                    crop = it.get("crop")
                    if crop is not None and not _is_box(crop):
                        errs.append(f"{itag}.crop must be [x, y, w, h] in 0-1")
                    n_frame += 1
                    frames_used += 1
                elif typ == "mark":
                    tgt = it.get("target")
                    if not tgt:
                        errs.append(f"{itag}.target (id of a text/math/frame) is required")
                    elif tgt not in ids_here:
                        errs.append(f"{itag}.target '{tgt}' must be an id shown earlier in the same scene")
                    elif ids_here[tgt] == "frame":
                        shp = it.get("shape", "circle")
                        if shp == "arrow":
                            if not (_is_pt(it.get("from")) and _is_pt(it.get("to"))):
                                errs.append(f"{itag}: an arrow on a frame needs from:[x,y] and to:[x,y] in 0-1")
                        elif not _is_box(it.get("box")):
                            errs.append(f"{itag}: a mark on a frame needs box:[x,y,w,h] in 0-1")
                    if it.get("shape", "circle") not in SHAPES:
                        errs.append(f"{itag}.shape must be one of {SHAPES}")
                else:
                    errs.append(f"{itag}.type must be text, math, frame or mark")
        if n_text > 6:
            errs.append(f"{tag} shows {n_text} text/math items; max 6 per scene (start a new scene)")
        if n_frame > 2:
            errs.append(f"{tag} shows {n_frame} frames; max 2 per scene")
    if total > MAX_WCHARS_V2:
        errs.append(f"narration too long: {total:.0f} weighted chars; cut to ≤ {MAX_WCHARS_V2} (ideally 240-290)")
    elif total > WARN_WCHARS_V2:
        warns.append(f"narration is {total:.0f} weighted chars; the video will be close to 90 s and may be sped up; 240-290 is safer")
    elif total < 150:
        warns.append(f"narration is only {total:.0f} weighted chars; 240-290 makes a fuller lesson")
    if frames_used == 0:
        warns.append("no original-video frame is shown; showing the moment the student got stuck usually helps")
    return errs, warns


def _is_box(b) -> bool:
    return (isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b)
            and 0 <= b[0] <= 1 and 0 <= b[1] <= 1 and 0 < b[2] <= 1 and 0 < b[3] <= 1)


def _is_pt(p) -> bool:
    return isinstance(p, list) and len(p) == 2 and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in p)


# ============================================================================ speech
def _spoken(ch: str) -> bool:
    return ch not in PUNCT and not ch.isspace()


async def _edge_stream(text: str, voice: str, rate: str):
    import edge_tts  # type: ignore
    audio = bytearray()
    words = []
    c = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary")
    async for ch in c.stream():
        if ch["type"] == "audio":
            audio.extend(ch["data"])
        elif ch["type"] == "WordBoundary":
            s = ch["offset"] / 1e7
            words.append({"w": ch["text"], "s": s, "e": s + ch["duration"] / 1e7})
    return bytes(audio), words


def edge_synth(text: str, voice: str, rate_pct: int, mp3: Path) -> list[dict]:
    last = None
    if "openai-tts" not in _used_fallback_tts:
        for _ in range(3):
            try:
                audio, words = asyncio.run(_edge_stream(text, voice, f"{rate_pct:+d}%"))
                if len(audio) > 1000:
                    mp3.write_bytes(audio)
                    return words
            except Exception as e:  # transient network errors
                last = e
                time.sleep(1.0)
    if os.environ.get("OPENAI_API_KEY", "").strip():
        if "openai-tts" not in _used_fallback_tts:
            print(f"[tts] edge-tts unreachable ({last}); using OpenAI TTS for the rest")
        _used_fallback_tts.add("openai-tts")
        return openai_synth(text, rate_pct, mp3)
    raise RuntimeError(f"edge-tts failed for '{text[:16]}…': {last}. Try: pip install -U edge-tts")


def openai_synth(text: str, rate_pct: int, mp3: Path) -> list[dict]:
    """Last-resort voice when edge-tts is unreachable (key from the environment). It returns no word
    timestamps, so visuals are timed by character position instead."""
    import urllib.request
    body = json.dumps({"model": os.environ.get("ASKBACK_OPENAI_TTS_MODEL", "gpt-4o-mini-tts"), "voice": "coral",
                       "input": text, "response_format": "mp3",
                       "instructions": "用台灣華語朗讀，像親切、清楚的老師在講解。"}).encode("utf-8")
    req = urllib.request.Request("https://api.openai.com/v1/audio/speech", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY'].strip()}",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        raw = resp.read()
    if not rate_pct:
        mp3.write_bytes(raw)
        return []
    src = mp3.with_suffix(".raw.mp3")
    src.write_bytes(raw)
    r = run([ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
             "-af", f"atempo={1 + rate_pct / 100:.3f}", str(mp3)])
    if r.returncode:
        raise RuntimeError(r.stderr)
    return []


def to_wav(ff: str, src: Path, dst: Path, tempo: float = 1.0) -> float:
    af = [f"atempo={tempo:.4f}"] if abs(tempo - 1.0) > 1e-3 else []
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src)]
    if af:
        cmd += ["-af", ",".join(af)]
    cmd += ["-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le", str(dst)]
    r = run(cmd)
    if r.returncode:
        raise RuntimeError(r.stderr)
    with wave.open(str(dst), "rb") as w:
        return w.getnframes() / w.getframerate()


def _voice_items(beats: list[dict]) -> list[dict]:
    return [{"id": b["id"], "text": b.get("tts") or b["say"]} for b in beats]


def cached_clone(work: Path, beats: list[dict]) -> dict | None:
    """The cloned audio of the previous run (e.g. --preview) when the narration did not change."""
    try:
        meta = json.loads((work / "voice" / "voice.json").read_text(encoding="utf-8"))
        if meta.get("items") == _voice_items(beats) and all(Path(c["wav"]).exists() for c in meta["clips"]):
            return meta
    except Exception:
        pass
    return None


def clone_estimate(work: Path, beats: list[dict]) -> float | None:
    """Seconds voice.py will need for this narration, from the GPU timing made by setup.py (voice.py --warm)."""
    try:
        m = json.loads((work / "voice" / "ref.json").read_text(encoding="utf-8"))
        longest = max(wchars(it["text"]) for it in _voice_items(beats))
        return 25 + float(m["load_s"]) + 2.0 * float(m["sec_per_char"]) * longest + 1.5 * len(beats)
    except Exception:
        return None


def clone_synth(task: Path, beats: list[dict], work: Path, timeout: int) -> dict | None:
    """Ask voice.py to clone the teacher for every beat. Returns its meta or None."""
    video = task / "input" / "prefix.mp4"
    if not video.exists():
        print("[voice] input/prefix.mp4 not found; using edge-tts")
        return None
    out_dir = work / "voice"
    items = work / "voice_items.json"
    item_list = _voice_items(beats)
    meta = cached_clone(work, beats)
    if meta:  # same narration as last time (e.g. after --preview): reuse the cloned audio
        print("[voice] narration unchanged; reusing the cloned audio from the previous run")
        return meta
    items.write_text(json.dumps(item_list, ensure_ascii=False), encoding="utf-8")
    cmd = [sys.executable, str(ROOT / "scripts" / "voice.py"), "--video", str(video), "--items", str(items),
           "--out-dir", str(out_dir), "--t", str(media_duration(ffmpeg_path(), video))]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"[voice] cloning exceeded {timeout}s; using edge-tts")
        return None
    for line in (r.stdout or "").splitlines():
        if line.startswith("[voice]"):
            print("  " + line)
    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()[-3:]
        print("[voice] cloning unavailable; using edge-tts" + (": " + " | ".join(tail) if tail else ""))
        return None
    return json.loads((out_dir / "voice.json").read_text(encoding="utf-8"))


# ============================================================================ alignment
def align_chars(text: str, words: list[dict], dur: float) -> list[float]:
    """Time (s, relative to beat start) at which each character of `text` is spoken."""
    chars = list(text)
    spoken_idx = [i for i, c in enumerate(chars) if _spoken(c)]
    times: list[float | None] = [None] * len(chars)
    # flatten recognised words into (char, time)
    src_chars, src_times = [], []
    for w in words or []:
        wt = [c for c in w["w"] if _spoken(c)]
        if not wt:
            continue
        span = max(0.01, w["e"] - w["s"])
        for k, c in enumerate(wt):
            src_chars.append(c)
            src_times.append(w["s"] + span * k / len(wt))
    if src_chars:
        tgt = "".join(chars[i] for i in spoken_idx)
        sm = difflib.SequenceMatcher(a=tgt, b="".join(src_chars), autojunk=False)
        for blk in sm.get_matching_blocks():
            for k in range(blk.size):
                times[spoken_idx[blk.a + k]] = src_times[blk.b + k]
    # interpolate the gaps (or everything, when there are no timestamps)
    known = [(i, t) for i, t in enumerate(times) if t is not None and _spoken(chars[i])]
    if not known:
        # weight punctuation as a short pause
        weights = [1.0 if _spoken(c) else 0.8 for c in chars]
        tot = sum(weights) or 1
        acc = 0.0
        out = []
        for wgt in weights:
            out.append(dur * 0.97 * acc / tot)
            acc += wgt
        return out
    first_i, first_t = known[0]
    last_i, last_t = known[-1]
    for i in range(len(chars)):
        if times[i] is not None and _spoken(chars[i]):
            continue
        if i < first_i:
            times[i] = first_t * i / max(1, first_i)
        elif i > last_i:
            times[i] = last_t + (dur - last_t) * (i - last_i) / max(1, len(chars) - last_i)
        else:
            lo = max(k for k, _ in known if k <= i)
            hi = min(k for k, _ in known if k >= i)
            tl, th = times[lo], times[hi]
            times[i] = tl if hi == lo else tl + (th - tl) * (i - lo) / (hi - lo)
    # monotonic
    out, m = [], 0.0
    for t in times:
        m = max(m, float(t))
        out.append(round(m, 3))
    return out


def chunk_ranges(text: str, limit: int = 20) -> list[list[int]]:
    chunks, start, last_p = [], 0, -1
    chars = list(text)
    for i, c in enumerate(chars):
        between_digits = 0 < i < len(chars) - 1 and chars[i - 1].isdigit() and chars[i + 1].isdigit()
        if c in "，。！？；：、,.!?;:" and not between_digits:
            last_p = i
            if i - start + 1 >= 8:
                chunks.append([start, i + 1]); start = i + 1; last_p = -1
                continue
        if i - start + 1 >= limit:
            cut = last_p + 1 if last_p >= start else i + 1
            chunks.append([start, cut]); start = cut; last_p = -1
    if start < len(chars):
        if chunks and len(chars) - start <= 3:
            chunks[-1][1] = len(chars)
        else:
            chunks.append([start, len(chars)])
    return chunks or [[0, len(chars)]]


# ============================================================================ frames
def extract_frame(ff: str, video: Path, t: float, out: Path) -> None:
    r = run([ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, t):.2f}", "-i", str(video),
             "-frames:v", "1", "-vf", "scale=1600:-2:flags=lanczos,unsharp=5:5:0.7", "-q:v", "2", str(out)])
    if r.returncode or not out.exists():
        raise RuntimeError(f"could not extract frame at {t}s: {r.stderr}")


def mmss(sec: float) -> str:
    sec = max(0, int(round(sec)))
    return f"{sec // 60:02d}:{sec % 60:02d}"


# ============================================================================ main pipeline
def run_v2(script: dict, args, task: Path) -> int:
    ff = ffmpeg_path()
    video = task / "input" / "prefix.mp4"
    prefix_dur = media_duration(ff, video) if video.exists() else None
    case = {}
    cpath = task / "input" / "case_input.json"
    if cpath.exists():
        case = json.loads(cpath.read_text(encoding="utf-8"))
    t_q = float(case.get("timestamp_seconds") or prefix_dur or 0)
    question = case.get("question") or script.get("question") or ""
    intro_sec = round(max(3.0, min(5.2, 0.45 + len(question) * 0.035 + 1.4)), 2)

    errs, warns = validate(script, prefix_dur)
    total_chars = sum(wchars(b.get("say", "")) for s in script.get("scenes", []) for b in s.get("beats", []))
    n_beats = sum(len(s.get("beats", [])) for s in script.get("scenes", []))
    print(f"script v2: {len(script.get('scenes', []))} scenes, {n_beats} beats, {total_chars:.0f} weighted chars, style={script.get('style')}")
    for w in warns:
        print(f"  warning: {w}")
    if errs:
        print("script.json is invalid:\n  - " + "\n  - ".join(errs))
        return 2
    print("script ok")
    if args.check:
        return 0

    work = Path(args.work)
    out = Path(args.out)
    pub = work / "motion_public"
    for d in (work / "audio", pub / "frames", pub / "fonts"):
        d.mkdir(parents=True, exist_ok=True)

    # ---- give every beat and item an id
    beats = []
    for si, sc in enumerate(script["scenes"]):
        sc.setdefault("id", f"s{si+1}")
        for bi, b in enumerate(sc["beats"]):
            b.setdefault("id", f"{sc['id']}b{bi+1}")
            beats.append(b)
            for ii, it in enumerate(b.get("show") or []):
                it.setdefault("id", f"{b['id']}i{ii+1}")

    # ---- speech
    voice = script.get("voice") or DEFAULT_VOICE
    tts, voice_meta, tempo, rate = "edge-tts", None, 1.0, 0
    clips: dict[str, dict] = {}
    if args.voice in ("auto", "clone"):
        timeout = args.clone_timeout
        skip = None
        if args.voice == "clone":
            wait_setup(task, "clone", 1200)
        elif not cached_clone(work, beats) and elapsed(task) is not None:
            # setup.py ran, so we know the clock: clone only if it fits before the time limit
            room = BUDGET_SEC - CLONE_RESERVE_SEC - elapsed(task)
            state, why = wait_setup(task, "clone", max(0.0, min(180.0, room - 60)))
            room = BUDGET_SEC - CLONE_RESERVE_SEC - elapsed(task)
            need = clone_estimate(work, beats)
            if state != "ok":
                skip = why or "voice-cloning setup is still downloading"
            elif room < max(45.0, need or 0):
                skip = (f"about {need:.0f}s needed" if need else "too little time") + \
                       f", {max(0, room):.0f}s left before the time limit"
            else:
                timeout = int(min(timeout, room))
        if skip:
            print(f"[voice] not cloning ({skip}); using edge-tts")
        else:
            print(f"voice={args.voice}: trying to clone the teacher's voice (timeout {timeout}s)")
            voice_meta = clone_synth(task, beats, work, timeout)
        if voice_meta:
            tts = "qwen3-tts-clone"
            for c in voice_meta["clips"]:
                clips[c["id"]] = {"src": Path(c["wav"]), "words": c.get("words", [])}

    def synth_all() -> float:
        total = 0.0
        for b in beats:
            wav = work / "audio" / f"{b['id']}.wav"
            if tts == "edge-tts":
                mp3 = work / "audio" / f"{b['id']}.mp3"
                words = edge_synth(b.get("tts") or b["say"], voice, rate, mp3)
                d = to_wav(ff, mp3, wav)
                b["_words"] = words
            else:
                d = to_wav(ff, clips[b["id"]]["src"], wav, tempo)
                b["_words"] = [{"w": w["w"], "s": w["s"] / tempo, "e": w["e"] / tempo} for w in clips[b["id"]]["words"]]
            b["_wav"], b["_dur"] = wav, d
            total += d + float(b.get("think") or 0)
        return total

    def total_len(speech: float) -> float:
        return intro_sec + OUTRO_SEC + speech + GAP_BEAT * len(beats) + GAP_SCENE * len(script["scenes"])

    print(f"TTS: {tts}" + ("" if tts != "edge-tts" else f" ({voice})"))
    speech = synth_all()
    total = total_len(speech)
    print(f"  speech {speech:.1f}s -> video {total:.1f}s")
    if total > MAX_SEC:
        need = total / (TARGET_MAX + 1)
        if tts == "edge-tts":
            rate = min(30, math.ceil((need - 1) * 100) + 3)
        else:
            tempo = min(1.3, need + 0.02)
        print(f"  too long; re-synthesising at {'rate +%d%%' % rate if tts == 'edge-tts' else 'tempo x%.2f' % tempo}")
        speech = synth_all()
        total = total_len(speech)
        print(f"  speech {speech:.1f}s -> video {total:.1f}s")
        if total > MAX_SEC:
            print(f"TOO LONG: {total:.1f}s even when sped up. Cut about {int((total - TARGET_MAX) * 3.8) + 10} "
                  f"characters of narration and re-render.")
            return 3
    outro = OUTRO_SEC + max(0.0, MIN_SEC + 0.5 - total)

    # ---- timeline
    cursor = intro_sec
    scenes_out = []
    for si, sc in enumerate(script["scenes"]):
        if si:
            cursor += GAP_SCENE
        s_start = cursor
        items_out, beats_out = [], []
        for b in sc["beats"]:
            b_start = cursor + GAP_BEAT / 2
            rel = align_chars(b["say"], b["_words"], b["_dur"])
            chars = [round(b_start + x, 3) for x in rel]
            speech_end = b_start + b["_dur"]
            th = float(b.get("think") or 0)
            think = [round(speech_end, 3), round(speech_end + th, 3)] if th else None
            b_end = speech_end + th + GAP_BEAT / 2
            emph = []
            for ph in b.get("emphasize") or []:
                k = b["say"].find(ph)
                if k >= 0:
                    emph.append([k, k + len(ph)])

            def cue(at: str | None, default_offset: float = 0.12) -> float:
                if at:
                    k = b["say"].find(at)
                    if k >= 0:
                        return chars[k]
                return b_start + default_offset

            for it in b.get("show") or []:
                appear = round(cue(it.get("at")), 3)
                typ = it["type"]
                o = {"id": it["id"], "type": typ, "appear": appear}
                if typ == "text":
                    txt = it["text"].translate(SYMBOL_MAP)
                    o.update(text=txt, role=it.get("role", "line"),
                             writeDur=round(min(1.8, max(0.5, wchars(txt) * 0.075)), 2))
                elif typ == "math":
                    o.update(tex=it["tex"], role=it.get("role", "line") if it.get("role") in ROLES else "line", writeDur=1.0)
                elif typ == "frame":
                    tsec = float(it["t"])
                    name = f"frames/{it['id']}.jpg"
                    extract_frame(ff, video, min(tsec, (prefix_dur or tsec) - 0.05), pub / name)
                    from PIL import Image as _Im
                    with _Im.open(pub / name) as _im:
                        aspect = round(_im.width / _im.height, 4)
                    zoom_at = cue(it.get("zoom_at"), 0) if it.get("zoom_at") else appear + 0.7
                    o.update(src=name, caption=it.get("caption") or f"原片 {mmss(tsec)}", aspect=aspect,
                             crop=it.get("crop"), zoomAt=round(zoom_at, 3))
                elif typ == "mark":
                    tgt = next((x for x in items_out if x["id"] == it["target"]), None)
                    if tgt is not None:
                        ready = tgt["appear"] + (tgt.get("writeDur", 0.45) if tgt["type"] != "frame" else 0.5) + 0.15
                        o["appear"] = round(max(appear, ready), 3)
                    o.update(shape=it.get("shape", "circle"), target=it["target"], box=it.get("box"),
                             **{"from": it.get("from")}, to=it.get("to"), color=it.get("color"))
                items_out.append(o)
            for ph in b.get("emphasize") or []:
                k = b["say"].find(ph)
                if k < 0:
                    continue
                when = chars[k]
                for o in items_out:
                    if o["type"] == "text" and ph in o["text"] and o["appear"] <= when + 0.3 and "$" not in o["text"]:
                        j = o["text"].find(ph)
                        rng = [j, j + len(ph), round(max(when, o["appear"] + o["writeDur"]), 3)]
                        if not any(h[0] == rng[0] for h in o.setdefault("hl", [])):
                            o["hl"].append(rng)
            beats_out.append({"id": b["id"], "start": round(b_start, 3), "speechEnd": round(speech_end, 3),
                              "end": round(b_end, 3), "say": b["say"], "chars": chars, "emph": emph,
                              "chunks": chunk_ranges(b["say"]), "think": think})
            b["_start"] = b_start
            cursor = b_end
        if items_out and beats_out:
            first = min(items_out, key=lambda x: x["appear"])
            lead = first["appear"] - beats_out[0]["start"]
            if lead > 1.8:
                print(f"  note: scene {sc['id']} was empty for {lead:.1f}s; showing '{first['id']}' at the start")
                first["appear"] = round(beats_out[0]["start"] + 0.3, 3)
        scenes_out.append({"id": sc["id"], "heading": sc["heading"].translate(SYMBOL_MAP), "start": round(s_start, 3),
                           "end": round(cursor, 3), "items": items_out, "beats": beats_out})
    outro_start = cursor + 0.2
    duration = round(outro_start + outro, 3)

    # ---- narration track
    narr = pub / "narration.wav"
    n_total = int(math.ceil(duration * SR))
    pcm = bytearray(n_total * 2)
    for b in beats:
        with wave.open(str(b["_wav"]), "rb") as w:
            data = w.readframes(w.getnframes())
        off = int(b["_start"] * SR) * 2
        pcm[off:off + len(data)] = data[: max(0, len(pcm) - off)]
    with wave.open(str(narr), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(bytes(pcm))

    # ---- still frame behind the intro / outro: the question time, unless the script picks another
    t_frame = None
    if video.exists():
        t_frame = "frames/t_question.jpg"
        bt = script.get("backdrop_t")
        t_bg = bt if isinstance(bt, (int, float)) else (prefix_dur or t_q) - 0.3
        extract_frame(ff, video, max(0.0, min(t_bg, (prefix_dur or t_bg) - 0.05)), pub / t_frame)
    for f in ("NotoSansTC-VF.ttf", "LXGWWenKaiTC-Medium.ttf"):
        dst = pub / "fonts" / f
        if not dst.exists():
            try:
                os.link(ROOT / "assets" / "fonts" / f, dst)
            except OSError:
                shutil.copy2(ROOT / "assets" / "fonts" / f, dst)

    props = {
        "fps": FPS, "width": W, "height": H, "durationSec": duration, "style": script["style"],
        "title": script.get("title", ""), "badge": BADGE_TEXT,
        "question": question,
        "tLabel": mmss(t_q), "audio": "narration.wav", "introEnd": intro_sec, "outroStart": round(outro_start, 3),
        "tFrame": t_frame, "fonts": {"sans": "fonts/NotoSansTC-VF.ttf", "hand": "fonts/LXGWWenKaiTC-Medium.ttf"},
        "scenes": scenes_out,
    }
    props_path = work / "props.json"
    props_path.write_text(json.dumps(props, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"timeline: {duration:.1f}s ({len(scenes_out)} scenes, {len(beats)} beats) -> {props_path}")

    if getattr(args, "preview", None) is not None:
        secs = list(args.preview)
        if not secs:  # one still per scene, once all of its items (and marks) are on screen
            for sc in scenes_out:
                last = max([i["appear"] + 1.2 for i in sc["items"]] + [sc["start"] + 1.0])
                secs.append(round(min(last, sc["end"] - 0.2), 1))
        print("timeline (s): " + ", ".join(f"{sc['id']} {sc['start']:.1f}-{sc['end']:.1f}" for sc in scenes_out))
        return render_preview(props_path, pub, work / "preview", secs, duration, task)
    out.parent.mkdir(parents=True, exist_ok=True)
    renderer = "remotion"
    ok = False
    if not args.no_motion:
        timeout = args.motion_timeout
        el = elapsed(task)
        if el is not None:  # past the limit a static video beats no video: leave time for the fallback
            timeout = int(max(120, min(timeout, BUDGET_SEC - 90 - el)))
        ok = render_remotion(props_path, pub, out, timeout, task)
    if not ok:
        renderer = "pillow"
        print("rendering with the built-in Pillow fallback (static frames, same timing and voice)")
        render_pillow(props, pub, work, out, ff)

    final = media_duration(ff, out)
    if tts == "edge-tts" and _used_fallback_tts:
        tts = "openai-tts"
    report = {
        "output": str(out), "script": str(args.script), "format": "v2", "renderer": renderer, "tts": tts,
        "voice": (voice_meta or {}).get("model", voice), "tempo": f"x{tempo:.2f}" if tts != "edge-tts" else f"{rate:+d}%",
        "voice_ref": ({k: voice_meta["ref"].get(k) for k in ("method", "start_s", "seconds", "segments", "speakers")}
                      | {"ref_text": voice_meta.get("ref_text")}) if voice_meta else None,
        "seconds": round(final, 2), "style": script["style"], "scenes": len(scenes_out), "beats": len(beats),
        "frames_shown": sum(1 for s in scenes_out for i in s["items"] if i["type"] == "frame"),
        "marks": sum(1 for s in scenes_out for i in s["items"] if i["type"] == "mark"),
        "badge": BADGE_TEXT,
    }
    (out.parent / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {out}  ({final:.1f} s, renderer={renderer}, tts={tts})")
    if not (MIN_SEC <= final <= MAX_SEC):
        print(f"duration {final:.1f}s is outside 30-90 s; please report this as a renderer bug")
        return 3
    print("duration within 30-90 s: OK")
    return 0


# ============================================================================ background setup (scripts/setup.py)
def setup_status(task: Path) -> dict | None:
    try:
        return json.loads((task / "work" / "setup" / "status.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def elapsed(task: Path) -> float | None:
    """Seconds since setup.py was started (about when the agent began), or None if it never ran."""
    st = setup_status(task)
    return time.time() - float(st["started"]) if st and st.get("started") else None


def wait_setup(task: Path, part: str, limit: float) -> tuple[str, str]:
    """Final state of a background setup part: ok / fail / skip; 'running' if still busy after
    `limit` seconds; 'gone' if the background process died; 'none' if setup.py never ran."""
    t0, said = time.time(), False
    while True:
        st = setup_status(task)
        if not st:
            return "none", ""
        s = st.get(part) or {}
        if s.get("state") not in ("queued", "running"):
            return s.get("state", "none"), s.get("detail", "")
        if st.get("done") or time.time() - float(st.get("beat", 0)) > 30:
            return "gone", "background setup stopped before finishing"
        if time.time() - t0 >= limit:
            return "running", ""
        if not said:
            print(f"[setup] waiting for the background {part} install (up to {limit:.0f}s)…")
            said = True
        time.sleep(3)


# ============================================================================ Remotion
def node_exe() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    try:
        import nodejs_wheel  # type: ignore
        p = Path(nodejs_wheel.__file__).parent
        for cand in (p / "node.exe", p / "bin" / "node"):
            if cand.exists():
                return str(cand)
    except ImportError:
        pass
    return None


def npm_cli(node: str) -> list[str] | None:
    found = shutil.which("npm")
    if found:
        return [found]
    p = Path(node).resolve().parent
    for cand in (p / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js",
                 p.parent / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js"):
        if cand.exists():
            return [node, str(cand)]
    return None


def render_remotion(props_path: Path, pub: Path, out: Path, timeout: int, task: Path) -> bool:
    motion = ROOT / "motion"
    node, env = _motion_env()
    if not node:
        print("[motion] Node.js not found (pip install -r requirements.txt installs it); using fallback")
        return False
    el = elapsed(task)
    state, _ = wait_setup(task, "motion", max(30.0, min(300.0, BUDGET_SEC - 150 - el)) if el is not None else 300)
    if state == "running":
        print("[motion] background install is still running; using fallback")
        return False
    if not ensure_motion(node, env):
        print("[motion] using fallback")
        return False
    cli = motion / "node_modules" / "@remotion" / "cli" / "remotion-cli.js"
    conc = max(1, min(8, (os.cpu_count() or 2) - 1))
    cmd = [node, str(cli), "render", "src/index.ts", "Lesson", str(out.resolve()),
           f"--props={props_path.resolve()}", f"--public-dir={pub.resolve()}", f"--concurrency={conc}",
           "--log=warn"]
    print(f"[motion] rendering with Remotion (concurrency {conc})…")
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=motion, env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"[motion] render exceeded {timeout}s; using fallback")
        return False
    if r.returncode or not out.exists():
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-8:]
        print("[motion] render failed:\n    " + "\n    ".join(tail))
        return False
    print(f"[motion] done in {time.time() - t0:.0f}s")
    return True


def _motion_env() -> tuple[str | None, dict]:
    node = node_exe()
    env = dict(os.environ)
    if node:
        env["PATH"] = str(Path(node).parent) + os.pathsep + env.get("PATH", "")
    return node, env


def ensure_motion(node: str, env: dict) -> bool:
    motion = ROOT / "motion"
    if (motion / "node_modules" / "@remotion" / "cli").exists():
        return True
    npm = npm_cli(node)
    if not npm:
        print("[motion] npm not found")
        return False
    print("[motion] installing animation engine (first run, ~1-3 min)…")
    r = subprocess.run(npm + ["ci", "--no-audit", "--no-fund"], cwd=motion, env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=900)
    if r.returncode:
        print("[motion] npm ci failed: " + " | ".join((r.stderr or r.stdout).strip().splitlines()[-4:]))
        return False
    return True


def render_preview(props_path: Path, pub: Path, out_dir: Path, secs: list[float], duration: float, task: Path) -> int:
    node, env = _motion_env()
    state, _ = wait_setup(task, "motion", 120)
    if not node or state == "running" or not ensure_motion(node, env):
        print("[preview] animation engine unavailable; run the full render instead (it has a fallback)")
        return 1
    secs = [min(max(0.0, s), duration - 0.05) for s in secs]
    cmd = [node, str(ROOT / "motion" / "stills.mjs"), str(props_path.resolve()), str(pub.resolve()),
           str(out_dir.resolve())] + [f"{s:.2f}" for s in secs]
    print(f"[preview] rendering {len(secs)} still(s)…")
    r = subprocess.run(cmd, cwd=ROOT / "motion", env=env, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=600)
    if r.returncode:
        print("[preview] failed:\n    " + "\n    ".join((r.stderr or r.stdout).strip().splitlines()[-8:]))
        return 1
    for line in r.stdout.splitlines():
        if line.strip().endswith(".png"):
            print("  " + line.strip())
    print(f"[preview] video would be {duration:.1f}s. Open the PNGs above; when they look right, run render.py without --preview.")
    return 0


# ============================================================================ Pillow fallback
def render_pillow(props: dict, pub: Path, work: Path, out: Path, ff: str) -> None:
    from PIL import Image, ImageDraw

    pal = {
        "board": dict(bg="#1E3A2F", ink="#F4F0E4", accent="#FFD54A", muted="#BFD3C6", wrong="#FF9BA8", right="#9BE8A9"),
        "slides": dict(bg="#FFFFFF", ink="#1E293B", accent="#2563EB", muted="#64748B", wrong="#DC2626", right="#15803D"),
        "cards": dict(bg="#FFF6E5", ink="#2B2118", accent="#E8590C", muted="#7A6A58", wrong="#C92A2A", right="#2B8A3E"),
    }[props["style"]]
    S = 2 / 3  # draw at 1280x720

    def font(sz, w="Regular"):
        return load_font(int(sz * S), w)

    def badge(d):
        f = font(26, "Medium")
        tw = d.textlength(props["badge"], font=f)
        d.rounded_rectangle([1280 - 24 - tw - 24, 18, 1280 - 24, 58], radius=8, fill=(0, 0, 0, 160))
        d.text((1280 - 24 - tw - 12, 24), props["badge"], font=f, fill="white")

    def cover(img_path):
        im = Image.open(pub / img_path).convert("RGB").resize((1280, 720))
        return im

    events = {0.0, props["introEnd"], props["outroStart"], props["durationSec"]}
    for sc in props["scenes"]:
        events.add(sc["start"])
        for it in sc["items"]:
            events.add(it["appear"])
        for b in sc["beats"]:
            events.add(b["start"])
            for a, _ in b["chunks"]:
                events.add(b["chars"][a])
    times = sorted(t for t in events if 0 <= t <= props["durationSec"])
    fdir = work / "fallback"
    fdir.mkdir(exist_ok=True)
    lst = []
    for k in range(len(times) - 1):
        t0, t1 = times[k], times[k + 1]
        if t1 - t0 < 0.04:
            continue
        tm = (t0 + t1) / 2
        img = Image.new("RGB", (1280, 720), pal["bg"])
        d = ImageDraw.Draw(img, "RGBA")
        if tm < props["introEnd"] or tm >= props["outroStart"]:
            if props["tFrame"]:
                img.paste(cover(props["tFrame"]).point(lambda v: int(v * 0.45)))
                d = ImageDraw.Draw(img, "RGBA")
            if tm < props["introEnd"]:
                d.text((64, 100), f"原片 {props['tLabel']}　學生在這裡卡住了", font=font(34, "Bold"), fill=pal["accent"])
                y = 200
                for ln in wrap_cjk(d, props["question"], font(48, "Medium"), 1100):
                    d.text((64, y), ln, font=font(48, "Medium"), fill="white"); y += 48
            else:
                d.text((300, 320), f"▶ 回到原片 {props['tLabel']}，繼續看", font=font(56, "Bold"), fill="white")
        else:
            sc = next((s for s in props["scenes"] if s["start"] <= tm < s["end"] + 0.6), props["scenes"][-1])
            d.text((64, 80), sc["heading"], font=font(64, "Bold"), fill=pal["accent"])
            vis = [i for i in sc["items"] if i["appear"] <= tm]
            frames = [i for i in vis if i["type"] == "frame"]
            x0, y = (64, 175)
            if frames:
                fr = frames[-1]
                fh = 375
                fw = int(round(fh * fr.get("aspect", 16 / 9)))
                im = Image.open(pub / fr["src"]).convert("RGB").resize((fw, fh))
                img.paste(im, (64, 175))
                for m in vis:
                    if m["type"] == "mark" and m["target"] == fr["id"]:
                        if m.get("box"):
                            bx = m["box"]
                            r = [64 + bx[0] * fw, 175 + bx[1] * fh, 64 + (bx[0] + bx[2]) * fw, 175 + (bx[1] + bx[3]) * fh]
                            (d.ellipse if m["shape"] == "circle" else d.rectangle)(r, outline=pal["accent"], width=5)
                        elif m.get("from") and m.get("to"):
                            d.line([64 + m["from"][0] * fw, 175 + m["from"][1] * fh, 64 + m["to"][0] * fw,
                                    175 + m["to"][1] * fh], fill=pal["accent"], width=5)
                x0 = 64 + fw + 30
            for i in vis:
                if i["type"] not in ("text", "math"):
                    continue
                txt = i.get("text") or i.get("tex", "").replace("\\", "")
                col = {"wrong": pal["wrong"], "right": pal["right"], "key": pal["accent"], "note": pal["muted"]}.get(i.get("role"), pal["ink"])
                f = font(44 if frames else 52, "Medium")
                for ln in wrap_cjk(d, txt.replace("$", ""), f, 1280 - x0 - 40):
                    d.text((x0, y), ln, font=f, fill=col); y += int(f.size * 1.35)
                    if any(m["type"] == "mark" and m["target"] == i["id"] for m in vis):
                        d.line([x0, y - 6, x0 + d.textlength(ln, font=f), y - 6], fill=pal["accent"], width=4)
                y += 8
            beat = next((b for b in sc["beats"] if b["start"] - 0.05 <= tm < b["end"] + 0.05), None)
            if beat and tm <= beat["speechEnd"] + 0.5:
                ci = 0
                for n, (a, _) in enumerate(beat["chunks"]):
                    if tm >= beat["chars"][a] - 0.08:
                        ci = n
                a, bb = beat["chunks"][ci]
                sub = beat["say"][a:bb]
                f = font(44, "Medium")
                tw = d.textlength(sub, font=f)
                d.rounded_rectangle([640 - tw / 2 - 20, 640, 640 + tw / 2 + 20, 690], radius=10, fill=(0, 0, 0, 170))
                d.text((640 - tw / 2, 646), sub, font=f, fill="white")
        badge(d)
        p = fdir / f"f{k:04d}.png"
        img.save(p)
        lst.append((p, t1 - t0))
    fl = work / "fallback_frames.txt"
    with fl.open("w", encoding="utf-8") as f:
        for p, dsec in lst:
            f.write(f"file '{p.resolve().as_posix()}'\nduration {dsec:.3f}\n")
        f.write(f"file '{lst[-1][0].resolve().as_posix()}'\n")
    r = run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(fl),
             "-i", str(pub / "narration.wav"), "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-r", "30",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-t", f"{props['durationSec']:.3f}",
             "-movflags", "+faststart", str(out)])
    if r.returncode:
        raise RuntimeError(r.stderr)
