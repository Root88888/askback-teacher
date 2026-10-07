#!/usr/bin/env python3
"""Voice cloning layer: make the narration sound like the teacher in input/prefix.mp4.

    python scripts/voice.py --video input/prefix.mp4 --script work/script.json --out-dir work/audio_clone
    python scripts/voice.py --probe          # 0 = cloning possible here, 1 = not (prints why)

Pipeline (all under --out-dir):
  1. ref_full.wav   16 kHz mono audio of the whole prefix
  2. ref.wav        the best 15 s window (continuous speech, no gaps), peak-normalised
  3. ref.json       transcript of ref.wav from faster-whisper (Qwen3-TTS needs ref_text)
  4. sN.wav         one clip per scene, cloned with Qwen3-TTS-12Hz-1.7B-Base (zero-shot)

render.py runs this as a subprocess with a timeout and falls back to edge-tts if it
fails, so this file may import heavy packages freely. Requires a CUDA GPU in practice
(CPU works but is far too slow for the 15-minute budget).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

MODEL_DEFAULT = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
REF_SECONDS = 15.0
SKIP_HEAD = 3.0


def ffmpeg_path() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    import imageio_ffmpeg  # type: ignore
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe() -> tuple[bool, str]:
    try:
        import torch  # type: ignore
    except ImportError:
        return False, "torch not installed (see SKILL.md step 0: install the CUDA torch wheel, then requirements-clone.txt)"
    if not torch.cuda.is_available():
        drv = shutil.which("nvidia-smi")
        if drv:
            try:
                out = subprocess.run([drv, "--query-gpu=name,driver_version", "--format=csv,noheader"],
                                     capture_output=True, text=True, timeout=20).stdout.strip()
            except Exception:
                out = ""
            if out:
                return False, (f"GPU present ({out}) but torch {torch.__version__} cannot use it. "
                               "The torch wheel does not match the driver: reinstall torch with the CUDA version "
                               "nvidia-smi reports (12.x -> --index-url https://download.pytorch.org/whl/cu124, "
                               "11.x -> .../whl/cu118), then run --probe again.")
        return False, "no CUDA GPU (nvidia-smi not found)"
    for mod in ("qwen_tts", "faster_whisper", "soundfile"):
        try:
            __import__(mod)
        except ImportError:
            return False, f"{mod} not installed (pip install -r requirements-clone.txt)"
    try:
        name = torch.cuda.get_device_name(0)
        free, total = torch.cuda.mem_get_info()
        if total < 7 * 2**30:
            return False, f"GPU too small ({total/2**30:.1f} GB): {name}"
        return True, f"{name}, {free/2**30:.1f} GB free"
    except Exception as e:  # pragma: no cover
        return False, f"cuda error: {e}"


def extract_reference(video: Path, out_dir: Path, seconds: float = REF_SECONDS, skip_head: float = SKIP_HEAD) -> dict:
    import numpy as np
    import soundfile as sf
    ff = ffmpeg_path()
    full = out_dir / "ref_full.wav"
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-vn", "-ac", "1",
                    "-ar", "16000", "-c:a", "pcm_s16le", str(full)], check=True)
    x, sr = sf.read(str(full), dtype="float32")
    hop = sr
    n = len(x) // hop
    w = int(seconds)
    if n <= w + int(skip_head):
        start = 0
        w = max(1, n)
    else:
        rms = np.array([np.sqrt(np.mean(x[i*hop:(i+1)*hop] ** 2)) for i in range(n)])
        best, best_score = int(skip_head), -1.0
        for s in range(int(skip_head), n - w):
            score = float(rms[s:s+w].min())
            if score > best_score:
                best, best_score = s, score
        start = best
    clip = x[start*sr:(start+w)*sr]
    clip = clip / (np.abs(clip).max() + 1e-6) * 0.9
    ref = out_dir / "ref.wav"
    sf.write(str(ref), clip, sr)
    return {"ref_wav": str(ref), "start_s": start, "seconds": w}


def transcribe_reference(ref_wav: Path, device: str = "cuda") -> str:
    import soundfile as sf
    from faster_whisper import WhisperModel  # type: ignore
    model = WhisperModel("small", device=device, compute_type="float16" if device == "cuda" else "int8")
    wav, _ = sf.read(str(ref_wav), dtype="float32")   # pass an array: avoids the faster-whisper/av incompatibility
    segs, _ = model.transcribe(wav, language="zh", beam_size=5, initial_prompt="以下是台灣的教學影片，繁體中文。")
    return "".join(s.text for s in segs).strip()


def synthesize(scenes: list[dict], ref_wav: Path, ref_text: str, out_dir: Path, model_name: str) -> list[dict]:
    import torch  # type: ignore
    import soundfile as sf
    from qwen_tts import Qwen3TTSModel  # type: ignore
    t0 = time.time()
    model = Qwen3TTSModel.from_pretrained(model_name, device_map="cuda:0", dtype=torch.bfloat16)
    print(f"[voice] model loaded in {time.time()-t0:.1f}s")
    results = []
    for i, sc in enumerate(scenes):
        sid = sc.get("id") or f"s{i+1}"
        t1 = time.time()
        wavs, sr = model.generate_voice_clone(text=sc["narration"], language="Chinese",
                                              ref_audio=str(ref_wav), ref_text=ref_text)
        out = out_dir / f"{sid}.wav"
        sf.write(str(out), wavs[0], sr)
        dur = len(wavs[0]) / sr
        print(f"[voice] {sid}: {dur:5.1f}s audio in {time.time()-t1:4.1f}s")
        results.append({"id": sid, "wav": str(out), "seconds": round(dur, 2), "sr": sr})
    print(f"[voice] peak GPU memory {torch.cuda.max_memory_allocated()/2**30:.1f} GB")
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true", help="check GPU + packages; with --prefetch also download the models")
    ap.add_argument("--prefetch", action="store_true", help="download Qwen3-TTS and whisper-small into the cache now")
    ap.add_argument("--video")
    ap.add_argument("--script")
    ap.add_argument("--out-dir")
    ap.add_argument("--model", default=os.environ.get("ASKBACK_CLONE_MODEL", MODEL_DEFAULT))
    ap.add_argument("--ref-seconds", type=float, default=REF_SECONDS)
    a = ap.parse_args()

    ok, why = probe()
    if a.probe or a.prefetch:
        print(("clone available: " if ok else "clone NOT available: ") + why)
        if ok and a.prefetch:
            t0 = time.time()
            from huggingface_hub import snapshot_download  # type: ignore
            snapshot_download(a.model)
            from faster_whisper import WhisperModel  # type: ignore
            WhisperModel("small", device="cpu", compute_type="int8")
            print(f"models cached in {time.time()-t0:.0f}s")
        return 0 if ok else 1
    if not ok:
        print(f"[voice] cannot clone: {why}")
        return 1
    if not (a.video and a.script and a.out_dir):
        print("need --video --script --out-dir")
        return 2
    print(f"[voice] {why}")
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    scenes = json.loads(Path(a.script).read_text(encoding="utf-8"))["scenes"]

    t0 = time.time()
    ref = extract_reference(Path(a.video), out_dir, a.ref_seconds)
    print(f"[voice] reference: {ref['seconds']}s from {ref['start_s']}s")
    ref_text = transcribe_reference(Path(ref["ref_wav"]))
    print(f"[voice] ref_text ({time.time()-t0:.1f}s): {ref_text}")
    if len(ref_text) < 5:
        print("[voice] reference transcript too short; giving up")
        return 1
    clips = synthesize(scenes, Path(ref["ref_wav"]), ref_text, out_dir, a.model)
    meta = {"model": a.model, "ref": ref, "ref_text": ref_text, "clips": clips,
            "total_seconds": round(time.time() - t0, 1)}
    (out_dir / "ref.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[voice] done in {meta['total_seconds']}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
