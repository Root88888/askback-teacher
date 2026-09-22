#!/usr/bin/env python3
"""DEV ONLY (agents: ignore). Build a TA-style sandbox for one case so we can
test the repo exactly the way the TA will run it.

    python dev/make_sandbox.py V05
    python dev/make_sandbox.py V05 --data ../askback-junyi --out ../sandboxes

Result: <out>/<case>/input/ (from prepare_case.py), a fresh git clone of this
repo at <out>/<case>/askback-teacher/, an EMPTY venv at <out>/<case>/.venv-ta,
and the exact prompt to paste to Claude Code / Codex.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("case_id")
    ap.add_argument("--data", default=str(REPO.parent / "askback-junyi"), help="TA's material pack")
    ap.add_argument("--out", default=str(REPO.parent / "sandboxes"), help="where sandboxes live")
    ap.add_argument("--no-venv", action="store_true")
    args = ap.parse_args()

    data = Path(args.data).resolve()
    if not (data / "prepare_case.py").exists():
        sys.exit(f"prepare_case.py not found in {data}")
    box = Path(args.out).resolve() / args.case_id
    if box.exists():
        def _force_writable(func, path, _exc):  # git objects are read-only on Windows
            import os, stat
            os.chmod(path, stat.S_IWRITE)
            func(path)
        if sys.version_info >= (3, 12):
            shutil.rmtree(box, onexc=_force_writable)
        else:
            shutil.rmtree(box, onerror=_force_writable)
    box.mkdir(parents=True)

    # 1) input/ exactly as the TA makes it
    tmp = box / "_prep"
    subprocess.run([sys.executable, "prepare_case.py", args.case_id, "--out", str(tmp)],
                   cwd=data, check=True)
    shutil.move(str(tmp / args.case_id), str(box / "input"))
    tmp.rmdir()

    # 2) fresh clone of the current HEAD (uncommitted changes are NOT included)
    subprocess.run(["git", "clone", "-q", str(REPO), str(box / "askback-teacher")], check=True)
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True,
                          text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=REPO, capture_output=True, text=True).stdout.strip()

    # 3) empty venv so the agent must follow SKILL.md step 0
    py = None
    if not args.no_venv:
        subprocess.run([sys.executable, "-m", "venv", str(box / ".venv-ta")], check=True)
        py = box / ".venv-ta" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")

    print(f"\nsandbox: {box}")
    print(f"repo @ {head}" + ("  (WARNING: working tree has uncommitted changes not in the clone)" if dirty else ""))
    print("input:", ", ".join(p.name for p in sorted((box / 'input').iterdir())))
    print("\n--- prompt to paste (working directory = the sandbox) ---")
    print("這個目錄裡已經下載好一個 repo：askback-teacher/。請完整讀過它的說明後，照它的做法為 input/ 裡的這一題產生補充教學影片。")
    if py:
        print(f"（環境：請一律用 {py} 當作 python 指令。）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
