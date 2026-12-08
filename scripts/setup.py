#!/usr/bin/env python3
"""Start the slow installs in the background so they finish while you prepare the lesson.

    python askback-teacher/scripts/setup.py            # returns within a second; work continues in the background
    python askback-teacher/scripts/setup.py --status   # what is ready so far
    python askback-teacher/scripts/setup.py --wait     # block until everything is done (not needed normally)

Run it right after `pip install -r askback-teacher/requirements.txt`. Background parts
(state: work/setup/status.json, log: work/setup/setup.log):

  motion  the animation engine: npm ci in motion/ plus its headless browser
  clone   only with an NVIDIA GPU of >= 8 GB: CUDA torch matched to the driver,
          requirements-clone.txt, and the Qwen3-TTS / whisper / speaker models

render.py reads status.json. It waits a bounded time for a part that is still running and
otherwise falls back (general voice, static frames), so a slow download never blocks the video.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
from render import ROOT, find_task_dir  # noqa: E402

PARTS = ("motion", "clone")
MIN_GPU_GB = 7.5
_lock = threading.Lock()


def state_dir() -> Path:
    d = find_task_dir() / "work" / "setup"
    d.mkdir(parents=True, exist_ok=True)
    return d


def read_status(d: Path) -> dict | None:
    try:
        return json.loads((d / "status.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def write_status(d: Path, st: dict) -> None:
    tmp = d / "status.json.tmp"
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, d / "status.json")


def alive(st: dict | None) -> bool:
    return bool(st) and not st.get("done") and time.time() - float(st.get("beat", 0)) < 30


# ---------------------------------------------------------------- background worker
def sh(cmd: list[str], timeout: int, cwd: Path | None = None, env: dict | None = None) -> tuple[int, str]:
    print("$ " + " ".join(cmd), flush=True)
    try:
        r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"
    out = (r.stdout or "") + (r.stderr or "")
    print(out[-3000:], flush=True)
    return r.returncode, out


def motion_part() -> tuple[str, str]:
    from lesson import _motion_env, npm_cli
    node, env = _motion_env()
    if not node:
        return "fail", "Node.js not found (pip install -r requirements.txt installs it)"
    motion = ROOT / "motion"
    if not (motion / "node_modules" / "@remotion" / "cli").exists():
        npm = npm_cli(node)
        if not npm:
            return "fail", "npm not found"
        rc, out = sh(npm + ["ci", "--no-audit", "--no-fund"], 900, cwd=motion, env=env)
        if rc:
            return "fail", "npm ci failed: " + " | ".join(out.strip().splitlines()[-3:])
    cli = motion / "node_modules" / "@remotion" / "cli" / "remotion-cli.js"
    rc, out = sh([node, str(cli), "browser", "ensure"], 600, cwd=motion, env=env)
    if rc:  # Remotion retries the download at render time; not fatal here
        return "ok", "engine installed; headless browser download failed, will retry at render"
    # one test still: proves the browser starts on this machine and warms the bundle cache
    pub = state_dir() / "pub"
    (pub / "fonts").mkdir(parents=True, exist_ok=True)
    for f in (ROOT / "assets" / "fonts").glob("*.ttf"):
        shutil.copy(f, pub / "fonts" / f.name)
    png = state_dir() / "smoke.png"
    rc, out = sh([node, str(cli), "still", "src/index.ts", "Lesson", str(png), "--frame=10",
                  f"--public-dir={pub}", "--log=warn"], 600, cwd=motion, env=env)
    if rc or not png.exists():
        hint = ""
        if "shared librar" in out or "libnss3" in out or "libgbm" in out:
            hint = (" (headless browser is missing Linux libraries; with root: apt-get install -y libnss3 "
                    "libdbus-1-3 libatk1.0-0 libatk-bridge2.0-0 libgbm1 libasound2 libxrandr2 libxkbcommon0 "
                    "libxfixes3 libxcomposite1 libxdamage1 libpango-1.0-0 libcairo2 libcups2)")
        return "fail", "test render failed" + hint + ": " + " | ".join(out.strip().splitlines()[-2:])
    return "ok", "engine, headless browser and a test render ready"


def gpu_info() -> tuple[float, str, str] | None:
    """(memory GB, name, CUDA version from the driver) of the first NVIDIA GPU, or None."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return None
    try:
        q = subprocess.run([smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=30).stdout.strip().splitlines()
        head = subprocess.run([smi], capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return None
    if not q:
        return None
    name, mem = [x.strip() for x in q[0].rsplit(",", 1)]
    m = re.search(r"CUDA Version:\s*([\d.]+)", head)
    return float(mem) / 1024, name, (m.group(1) if m else "")


def torch_cuda_ok() -> bool:
    rc = subprocess.run([sys.executable, "-c", "import torch,sys; sys.exit(0 if torch.cuda.is_available() else 1)"],
                        capture_output=True, timeout=300).returncode
    return rc == 0


def clone_part() -> tuple[str, str]:
    if os.environ.get("ASKBACK_NO_CLONE"):
        return "skip", "ASKBACK_NO_CLONE is set"
    g = gpu_info()
    if not g:
        return "skip", "no NVIDIA GPU (nvidia-smi not found)"
    mem, name, cuda = g
    if mem < MIN_GPU_GB:
        return "skip", f"GPU too small for voice cloning ({name}, {mem:.1f} GB < 8 GB)"
    pip = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q"]
    if not torch_cuda_ok():
        major = int(cuda.split(".")[0]) if cuda[:1].isdigit() else 12
        index = "https://download.pytorch.org/whl/" + ("cu118" if major < 12 else "cu124")
        # cu124 wheels stop at torch 2.6, which qwen-tts is known to work with
        spec = ["torch==2.6.0", "torchaudio==2.6.0"] if major >= 12 else ["torch", "torchaudio"]
        rc, out = sh(pip + ["--force-reinstall"] + spec + ["--index-url", index], 1200)
        if rc or not torch_cuda_ok():
            return "fail", f"could not install a CUDA torch for driver CUDA {cuda or '?'}"
    rc, out = sh(pip + ["-r", str(ROOT / "requirements-clone.txt")], 1200)
    if rc:
        return "fail", "requirements-clone.txt failed: " + " | ".join(out.strip().splitlines()[-2:])
    if not torch_cuda_ok():  # a dependency replaced torch with a CPU build
        return "fail", "torch lost CUDA support after installing requirements-clone.txt"
    rc, out = sh([sys.executable, str(ROOT / "scripts" / "voice.py"), "--prefetch"], 1800)
    if rc or "clone available" not in out:
        return "fail", "voice.py --prefetch: " + " | ".join(out.strip().splitlines()[-2:])
    task = find_task_dir()
    video = task / "input" / "prefix.mp4"
    note = ""
    if video.exists() and not (task / "input" / "prefix.vtt").exists():  # no subtitles: transcribe on the GPU
        rc, out = sh([sys.executable, str(ROOT / "scripts" / "transcribe.py")], 300)
        note = "; transcript in work/transcript.txt" if (task / "work" / "transcript.txt").exists() else ""
    if video.exists():  # pick the teacher's reference clip and time this GPU now, not at render time
        rc, out = sh([sys.executable, str(ROOT / "scripts" / "voice.py"), "--warm", "--video", str(video),
                      "--out-dir", str(task / "work" / "voice")], 900)
        if rc:
            return "fail", "could not prepare the teacher's voice: " + " | ".join(out.strip().splitlines()[-2:])
        m = re.search(r"warm: model load ([\d.]+)s, ([\d.]+)s per character", out)
        if m:
            return "ok", f"voice cloning ready on {name} (load {m.group(1)}s, {m.group(2)}s/char){note}"
    return "ok", f"voice cloning ready on {name} ({mem:.0f} GB){note}"


def worker(d: Path) -> None:
    st = read_status(d) or {}
    st.update({"pid": os.getpid(), "beat": time.time(), "done": False})
    for p in PARTS:
        st[p] = {"state": "running", "detail": "", "sec": None}
    write_status(d, st)

    def heartbeat():
        while True:
            time.sleep(5)
            with _lock:
                if st.get("done"):
                    return
                st["beat"] = time.time()
                write_status(d, st)

    def run_part(name, fn):
        t0 = time.time()
        try:
            state, detail = fn()
        except Exception as e:
            state, detail = "fail", f"{type(e).__name__}: {e}"
        with _lock:
            st[name] = {"state": state, "detail": detail, "sec": round(time.time() - t0)}
            write_status(d, st)
        print(f"== {name}: {state} ({detail}) in {time.time() - t0:.0f}s", flush=True)

    threading.Thread(target=heartbeat, daemon=True).start()
    threads = [threading.Thread(target=run_part, args=(p, fn)) for p, fn in (("motion", motion_part), ("clone", clone_part))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with _lock:
        st["done"] = True
        st["beat"] = time.time()
        write_status(d, st)


# ---------------------------------------------------------------- front end
def show(st: dict | None) -> None:
    if not st:
        print("setup has not been started (python askback-teacher/scripts/setup.py)")
        return
    el = time.time() - float(st.get("started", time.time()))
    print(f"setup started {el:.0f}s ago" + ("" if st.get("done") or alive(st) else " (background process is gone)"))
    for p in PARTS:
        s = st.get(p) or {}
        sec = f", {s['sec']}s" if s.get("sec") is not None else ""
        print(f"  {p:6s} {s.get('state', '?')}{sec}  {s.get('detail', '')}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--wait", action="store_true")
    ap.add_argument("--run", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    d = state_dir()
    if a.run:
        worker(d)
        return 0
    st = read_status(d)
    if a.status:
        show(st)
        return 0
    if a.wait:
        while alive(read_status(d)):
            time.sleep(3)
        show(read_status(d))
        return 0
    if alive(st) or (st and st.get("done")):
        show(st)
        return 0
    write_status(d, {"started": time.time(), "beat": time.time(), "done": False,
                     **{p: {"state": "queued", "detail": "", "sec": None} for p in PARTS}})
    log = open(d / "setup.log", "w", encoding="utf-8")
    kw: dict = {"stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL, "cwd": str(d)}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--run"], env=env, **kw)
    print("setup is running in the background: animation engine"
          + (" + voice cloning (GPU found)" if shutil.which("nvidia-smi") else "") + ".")
    print(f"  log: {d / 'setup.log'}   check: python askback-teacher/scripts/setup.py --status")
    print("Do not wait for it: go on with the lesson. render.py uses whatever is ready when you render.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
