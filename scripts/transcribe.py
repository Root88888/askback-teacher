#!/usr/bin/env python3
"""Optional: transcribe input/prefix.mp4 when there is no prefix.vtt.

    python scripts/transcribe.py            # -> work/transcript.txt (if a backend is available)

Backends, tried in order:
  1. OpenAI Whisper API   — used when the OPENAI_API_KEY environment variable is set
  2. faster-whisper       — used when the package is installed (pip install faster-whisper), CPU ok
  3. none                 — prints a notice and exits 0; the lesson can still be written from
                            case_input.json (context_summary) plus the frames from grab_frames.py

Never fails the pipeline: a missing backend is not an error.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import uuid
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
    here = Path.cwd().resolve()
    repo = Path(__file__).resolve().parent.parent
    for base in [here, *here.parents, repo.parent, repo]:
        if (base / "input" / "case_input.json").exists():
            return base / "input"
    sys.exit("input/ not found (looked in the working directory, its parents, and next to the repo)")


def extract_audio(ff: str, video: Path, wav: Path) -> None:
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video),
                        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        sys.exit(r.stderr)


def via_openai(wav: Path, key: str) -> str:
    """Whisper API through plain HTTPS (no SDK dependency)."""
    boundary = uuid.uuid4().hex
    body = b""
    def part(name: str, value: str) -> bytes:
        return (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n").encode()
    body += part("model", "whisper-1") + part("language", "zh") + part("response_format", "json")
    body += part("prompt", "以下是台灣的教學影片，繁體中文。")
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"audio.wav\"\r\n"
             f"Content-Type: audio/wav\r\n\r\n").encode() + wav.read_bytes() + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request("https://api.openai.com/v1/audio/transcriptions", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {key}",
                                          "Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=600) as resp:
        return json.loads(resp.read().decode("utf-8"))["text"]


def via_faster_whisper(wav: Path) -> str:
    import wave
    import numpy as np
    from faster_whisper import WhisperModel  # type: ignore
    # Pass a float array, not a path: newer PyAV versions break faster-whisper's own audio decoder.
    with wave.open(str(wav), "rb") as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    model = WhisperModel("small", device="cpu", compute_type="int8")
    segments, _ = model.transcribe(audio, language="zh", vad_filter=True,
                                   initial_prompt="以下是台灣的教學影片，繁體中文。")
    return "\n".join(f"[{s.start:6.1f}s] {s.text.strip()}" for s in segments)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=None, help="default: <input dir>/prefix.mp4")
    ap.add_argument("--out", default=None, help="default: <dir containing input/>/work/transcript.txt")
    args = ap.parse_args()

    inp = find_input_dir()
    video = Path(args.video) if args.video else inp / "prefix.mp4"
    out = Path(args.out) if args.out else inp.parent / "work" / "transcript.txt"
    out.parent.mkdir(parents=True, exist_ok=True)

    if (inp / "prefix.vtt").exists() and not args.video:
        print("input/prefix.vtt exists; read that instead (human subtitles beat ASR). Nothing to do.")
        return 0

    ff = ffmpeg_path()
    wav = out.parent / "prefix_16k.wav"
    extract_audio(ff, video, wav)

    key = os.environ.get("OPENAI_API_KEY", "").strip()
    text = None
    if key:
        try:
            print("transcribing with OpenAI Whisper API …")
            text = via_openai(wav, key)
        except Exception as e:
            print(f"  OpenAI transcription failed: {e}")
    fw_error = None
    if text is None:
        try:
            import faster_whisper  # noqa: F401
            has_fw = True
        except ImportError:
            has_fw = False
        if has_fw:
            try:
                print("transcribing with faster-whisper (small, CPU) … this can take a few minutes")
                text = via_faster_whisper(wav)
            except Exception as e:
                fw_error = f"{type(e).__name__}: {e}"
                print(f"  faster-whisper failed: {fw_error}")
    if text is None:
        why = f"faster-whisper failed ({fw_error})" if fw_error else "no OPENAI_API_KEY, faster-whisper not installed"
        print(f"No transcript ({why}).")
        print("That is fine: write the lesson from case_input.json (context_summary, misconception) "
              "and the frames in work/frames_src/. Do not stop here.")
        return 0

    out.write_text(text, encoding="utf-8")
    print(f"wrote {out} ({len(text)} chars)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
