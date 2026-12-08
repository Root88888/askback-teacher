#!/usr/bin/env python3
"""Voice cloning layer: make the narration sound like the teacher in input/prefix.mp4.

    python scripts/voice.py --video input/prefix.mp4 --items work/voice_items.json --out-dir work/voice
    python scripts/voice.py --probe          # 0 = cloning possible here, 1 = not (prints why)
    (legacy v1: --script work/script.json --out-dir work/audio_clone)

Pipeline (all under --out-dir):
  1. ref_full.wav   16 kHz mono audio of the whole prefix
  2. ref.wav        10-15 s of the MAIN teacher only: speech segments are embedded with an
                    ECAPA speaker model and clustered; the speaker who talks the most wins,
                    and segments close to the question time are preferred. Falls back to the
                    loudest continuous 15 s when speechbrain is unavailable.
  3. ref_text       transcript of ref.wav from faster-whisper (Qwen3-TTS needs it)
  4. <id>.wav       one clip per beat, cloned with Qwen3-TTS-12Hz-1.7B-Base (zero-shot),
                    plus word timestamps from faster-whisper (for word-synced visuals)
  5. voice.json     everything above, read by scripts/lesson.py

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


def _load_ecapa(savedir: Path, device: str):
    from speechbrain.inference.speaker import EncoderClassifier  # type: ignore
    kw = {}
    try:  # copy instead of symlink: symlinks need admin rights on Windows
        from speechbrain.utils.fetching import LocalStrategy  # type: ignore
        kw["local_strategy"] = LocalStrategy.COPY
    except Exception:
        pass
    return EncoderClassifier.from_hparams(source="speechbrain/spkrec-ecapa-voxceleb", savedir=str(savedir),
                                          run_opts={"device": device}, **kw)


def select_reference_by_speaker(video: Path, out_dir: Path, target: float = 13.0, max_len: float = 15.0,
                                 skip_head: float = SKIP_HEAD, device: str = "cuda") -> dict:
    """Pick 10-15 s spoken by the main speaker (most talk time), preferring segments near t."""
    import numpy as np
    import soundfile as sf
    import torch  # type: ignore
    from faster_whisper.vad import VadOptions, get_speech_timestamps  # type: ignore
    from sklearn.cluster import AgglomerativeClustering  # type: ignore
    from speechbrain.inference.speaker import EncoderClassifier  # type: ignore

    ff = ffmpeg_path()
    full = out_dir / "ref_full.wav"
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-vn", "-ac", "1",
                    "-ar", "16000", "-c:a", "pcm_s16le", str(full)], check=True)
    x, sr = sf.read(str(full), dtype="float32")
    total = len(x) / sr
    regions = [(r["start"] / sr, r["end"] / sr) for r in
               get_speech_timestamps(x, VadOptions(min_silence_duration_ms=280, speech_pad_ms=80))]
    regions = [(a, b) for a, b in regions if b - a >= 0.8]
    if not regions:
        raise RuntimeError("no speech found")
    win, hop = 1.5, 0.75
    wins = []  # (region index, start, end)
    for ri, (a, b) in enumerate(regions):
        t = a
        while t + 0.9 <= b:
            wins.append((ri, t, min(b, t + win)))
            t += hop
    savedir = Path(os.environ.get("HF_HOME", str(Path.home() / ".cache" / "huggingface"))) / "speechbrain-ecapa"
    enc = _load_ecapa(savedir, device)
    n = int(win * sr)
    embs = []
    with torch.no_grad():
        for k in range(0, len(wins), 64):
            batch = wins[k:k + 64]
            arr = np.zeros((len(batch), n), dtype=np.float32)
            lens = []
            for j, (_, a, b) in enumerate(batch):
                seg = x[int(a * sr):int(b * sr)][:n]
                arr[j, :len(seg)] = seg
                lens.append(max(0.05, len(seg) / n))
            e = enc.encode_batch(torch.from_numpy(arr).to(device), torch.tensor(lens, dtype=torch.float32).to(device))
            embs.append(e.squeeze(1).cpu().numpy())
    E = np.concatenate(embs)
    E = E / (np.linalg.norm(E, axis=1, keepdims=True) + 1e-9)
    if len(E) >= 2:
        labels = AgglomerativeClustering(n_clusters=None, distance_threshold=0.62, metric="cosine",
                                         linkage="average").fit_predict(E)
    else:
        labels = np.zeros(len(E), dtype=int)
    # main speaker: most talk time, with a bonus for talking in the last 40 % (right before the question)
    late = 0.6 * total
    score, share = {}, {}
    for (ri, a, b), lab in zip(wins, labels):
        lab = int(lab)
        score[lab] = score.get(lab, 0.0) + hop * (1.5 if a >= late else 1.0)
        share[lab] = share.get(lab, 0.0) + hop
    main = max(score, key=score.get)
    talk = sum(share.values()) or 1.0
    speakers = sum(1 for v in share.values() if v / talk >= 0.05)
    cands = []
    for ri, (a, b) in enumerate(regions):
        labs = [int(lab) for (r, _, _), lab in zip(wins, labels) if r == ri]
        if not labs or a < skip_head:
            continue
        purity = labs.count(main) / len(labs)
        if purity >= 0.75:
            closeness = a / total if total else 0.0
            cands.append((min(b - a, max_len) * (0.6 + 0.4 * closeness), a, b))
    if not cands:
        raise RuntimeError("no clean main-speaker segment")
    chosen, got = [], 0.0
    for _, a, b in sorted(cands, reverse=True):
        if got >= target:
            break
        take = min(b - a, max_len - got)
        if take < 0.8:
            continue
        chosen.append((a, a + take))
        got += take
    chosen.sort()
    gap = np.zeros(int(0.25 * sr), dtype=np.float32)
    pieces = []
    for a, b in chosen:
        pieces += [x[int(a * sr):int(b * sr)], gap]
    clip = np.concatenate(pieces[:-1])
    clip = clip / (np.abs(clip).max() + 1e-6) * 0.9
    ref = out_dir / "ref.wav"
    sf.write(str(ref), clip, sr)
    return {"ref_wav": str(ref), "method": "speaker-cluster", "start_s": round(chosen[0][0], 1),
            "seconds": round(len(clip) / sr, 1), "segments": [[round(a, 1), round(b, 1)] for a, b in chosen],
            "speakers": speakers, "main_share": round(share[main] / talk, 2)}


def pick_reference(video: Path, out_dir: Path, seconds: float = REF_SECONDS, device: str = "cuda") -> dict:
    try:
        return select_reference_by_speaker(video, out_dir, device=device)
    except Exception as e:  # speechbrain missing, no speech, ... -> loudest continuous window
        print(f"[voice] speaker-based selection unavailable ({type(e).__name__}: {e}); using energy window")
        r = extract_reference(video, out_dir, seconds)
        r["method"] = "energy-window"
        return r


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


def load_tts(model_name: str):
    import torch  # type: ignore
    from qwen_tts import Qwen3TTSModel  # type: ignore
    t0 = time.time()
    model = Qwen3TTSModel.from_pretrained(model_name, device_map="cuda:0", dtype=torch.bfloat16)
    print(f"[voice] model loaded in {time.time()-t0:.1f}s")
    return model


def spoken_len(text: str) -> int:
    return sum(1 for c in text if c.isalnum())


def clone_texts(model, texts: list[str], ref_wav: Path, ref_text: str) -> tuple[list, int]:
    """All beats in one batch (the reference prompt is encoded once); one at a time if that fails.
    A clip whose length is far off for its text (a batch member that never stopped, or was cut)
    is generated again on its own."""
    import numpy as np
    t1 = time.time()
    try:
        wavs, sr = model.generate_voice_clone(text=texts, language="Chinese", ref_audio=str(ref_wav), ref_text=ref_text)
        wavs = [np.asarray(w, dtype=np.float32) for w in wavs]
        print(f"[voice] {len(texts)} beats in one batch: {time.time()-t1:.1f}s")
    except Exception as e:  # e.g. out of memory
        print(f"[voice] batch failed ({type(e).__name__}: {e}); one beat at a time")
        wavs, sr = [], 24000
        for t in texts:
            w, sr = model.generate_voice_clone(text=t, language="Chinese", ref_audio=str(ref_wav), ref_text=ref_text)
            wavs.append(np.asarray(w[0], dtype=np.float32))
    for i, t in enumerate(texts):
        dur, expect = len(wavs[i]) / sr, 0.27 * max(1, spoken_len(t))
        if dur > max(4.0, 2.5 * expect) or dur < 0.35 * expect:
            w, sr = model.generate_voice_clone(text=t, language="Chinese", ref_audio=str(ref_wav), ref_text=ref_text)
            print(f"[voice] beat {i + 1}: {dur:.1f}s for {spoken_len(t)} chars looked wrong; regenerated "
                  f"({len(w[0]) / sr:.1f}s)")
            wavs[i] = np.asarray(w[0], dtype=np.float32)
    return wavs, sr


def synthesize_items(items: list[dict], ref_wav: Path, ref_text: str, out_dir: Path, model_name: str,
                     asr) -> list[dict]:
    """Clone every beat and recover word timestamps by running faster-whisper on the result.
    Clips are named by their text, so beats whose text did not change since the last run are reused."""
    import hashlib
    import soundfile as sf
    from scipy.signal import resample_poly  # type: ignore
    done: dict[str, dict] = {}
    prev = out_dir / "voice.json"
    if prev.exists():
        try:
            for c in json.loads(prev.read_text(encoding="utf-8"))["clips"]:
                if c.get("text") and Path(c["wav"]).exists():
                    done[c["text"]] = c
        except Exception:
            pass
    todo = [it for it in items if it["text"] not in done]
    if len(todo) < len(items):
        print(f"[voice] {len(items) - len(todo)} beat(s) unchanged since the last run; reusing their audio")
    if todo:
        import torch  # type: ignore
        model = load_tts(model_name)
        wavs, sr = clone_texts(model, [it["text"] for it in todo], ref_wav, ref_text)
        for it, y in zip(todo, wavs):
            t1 = time.time()
            path = out_dir / f"clip_{hashlib.md5(it['text'].encode('utf-8')).hexdigest()[:12]}.wav"
            sf.write(str(path), y, sr)
            y16 = resample_poly(y, 16000, sr).astype("float32") if sr != 16000 else y
            segs, _ = asr.transcribe(y16, language="zh", word_timestamps=True, beam_size=5,
                                     initial_prompt=it["text"], condition_on_previous_text=False)
            words = [{"w": w.word.strip(), "s": round(w.start, 3), "e": round(w.end, 3)}
                     for seg in segs for w in (seg.words or []) if w.word.strip()]
            dur = len(y) / sr
            print(f"[voice] {it['id']}: {dur:5.1f}s audio, {len(words)} words ({time.time()-t1:.1f}s to align)")
            done[it["text"]] = {"text": it["text"], "wav": str(path), "seconds": round(dur, 2), "sr": sr, "words": words}
        print(f"[voice] peak GPU memory {torch.cuda.max_memory_allocated()/2**30:.1f} GB")
    return [dict(done[it["text"]], id=it["id"]) for it in items]


def reference_for(video: Path, out_dir: Path, asr) -> tuple[dict, str]:
    """Main-teacher reference clip + its transcript, cached in ref.json (setup.py --warm makes it early)."""
    import soundfile as sf
    cache = out_dir / "ref.json"
    if cache.exists():
        try:
            m = json.loads(cache.read_text(encoding="utf-8"))
            if m.get("video_size") == video.stat().st_size and Path(m["ref"]["ref_wav"]).exists():
                print("[voice] reusing the reference prepared in the background")
                return m["ref"], m["ref_text"]
        except Exception:
            pass
    t0 = time.time()
    ref = pick_reference(video, out_dir)
    segs = ", ".join(f"{x0}-{x1}s" for x0, x1 in ref.get("segments", [])) or f"{ref['seconds']}s from {ref['start_s']}s"
    extra = (f"; {ref['speakers']} speaker(s), main speaker {int(ref['main_share'] * 100)}% of talk"
             if "speakers" in ref else "")
    print(f"[voice] reference ({ref['method']}): {segs}{extra}")
    wav, _ = sf.read(ref["ref_wav"], dtype="float32")
    rsegs, _ = asr.transcribe(wav, language="zh", beam_size=5, initial_prompt="以下是台灣的教學影片，繁體中文。")
    ref_text = "".join(x.text for x in rsegs).strip()
    print(f"[voice] ref_text ({time.time()-t0:.1f}s): {ref_text}")
    cache.write_text(json.dumps({"video_size": video.stat().st_size, "ref": ref, "ref_text": ref_text},
                                ensure_ascii=False, indent=1), encoding="utf-8")
    return ref, ref_text


def warm(video: Path, out_dir: Path, model_name: str) -> int:
    """Prepare everything that does not depend on the lesson: the reference clip and its transcript, and
    a timing of this machine (model load + seconds per character) so render.py can tell whether cloning
    fits in the time that is left."""
    from faster_whisper import WhisperModel  # type: ignore
    t0 = time.time()
    asr = WhisperModel("small", device="cuda", compute_type="float16")
    ref, ref_text = reference_for(video, out_dir, asr)
    if len(ref_text) < 5:
        print("[voice] reference transcript too short; cloning would not work for this video")
        return 1
    t1 = time.time()
    model = load_tts(model_name)
    load_s = time.time() - t1
    test = "我們先停一下，一起想一想，題目真正在問的是什麼。"
    t2 = time.time()
    clone_texts(model, [test], Path(ref["ref_wav"]), ref_text)
    spc = (time.time() - t2) / spoken_len(test)
    m = json.loads((out_dir / "ref.json").read_text(encoding="utf-8"))
    m.update({"load_s": round(load_s, 1), "sec_per_char": round(spc, 3), "warm_s": round(time.time() - t0, 1)})
    (out_dir / "ref.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[voice] warm: model load {load_s:.1f}s, {spc:.3f}s per character")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true", help="check GPU + packages; with --prefetch also download the models")
    ap.add_argument("--prefetch", action="store_true", help="download Qwen3-TTS and whisper-small into the cache now")
    ap.add_argument("--warm", action="store_true", help="with --video --out-dir: prepare the reference and time this GPU")
    ap.add_argument("--video")
    ap.add_argument("--script", help="legacy v1 script.json (one clip per scene)")
    ap.add_argument("--items", help="JSON list of {id, text}: one clip per beat, with word timestamps")
    ap.add_argument("--t", type=float, default=None, help="question time in seconds (informational)")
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
            try:
                from speechbrain.inference.speaker import EncoderClassifier  # type: ignore
                savedir = Path(os.environ.get("HF_HOME", str(Path.home() / ".cache" / "huggingface"))) / "speechbrain-ecapa"
                _load_ecapa(savedir, "cpu")
            except Exception as e:
                print(f"(speaker model not cached: {e}; reference selection will use the energy window)")
            print(f"models cached in {time.time()-t0:.0f}s")
        return 0 if ok else 1
    if not ok:
        print(f"[voice] cannot clone: {why}")
        return 1
    if not (a.video and a.out_dir and (a.script or a.items or a.warm)):
        print("need --video --out-dir and --items (or legacy --script)")
        return 2
    print(f"[voice] {why}")
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if a.warm:
        return warm(Path(a.video), out_dir, a.model)

    if a.items:
        from faster_whisper import WhisperModel  # type: ignore
        items = json.loads(Path(a.items).read_text(encoding="utf-8"))
        t0 = time.time()
        asr = WhisperModel("small", device="cuda", compute_type="float16")
        ref, ref_text = reference_for(Path(a.video), out_dir, asr)
        if len(ref_text) < 5:
            print("[voice] reference transcript too short; giving up")
            return 1
        clips = synthesize_items(items, Path(ref["ref_wav"]), ref_text, out_dir, a.model, asr)
        meta = {"model": a.model, "ref": ref, "ref_text": ref_text, "clips": clips, "items": items,
                "total_seconds": round(time.time() - t0, 1)}
        (out_dir / "voice.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[voice] done in {meta['total_seconds']}s")
        return 0

    scenes = json.loads(Path(a.script).read_text(encoding="utf-8"))["scenes"]

    t0 = time.time()
    ref = pick_reference(Path(a.video), out_dir, a.ref_seconds)
    print(f"[voice] reference ({ref['method']}): {ref['seconds']}s from {ref['start_s']}s")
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
