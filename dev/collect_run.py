#!/usr/bin/env python3
"""DEV ONLY (agents: ignore). Archive finished sandbox runs into runs/<case>/
and print a summary table of everything archived so far.

    python dev/collect_run.py V05 V06          # from ../sandboxes/<case>
    python dev/collect_run.py --sandbox path/to/box --case V05
    python dev/collect_run.py                  # just print the table
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
KEEP = [("output/answer.mp4", "answer.mp4"), ("output/report.json", "report.json"),
        ("work/script.json", "script.json"), ("work/frames.txt", "frames.txt")]


def archive(box: Path, case: str, runs: Path) -> str:
    dst = runs / case
    dst.mkdir(parents=True, exist_ok=True)
    missing = []
    for src, name in KEEP:
        p = box / src
        if p.exists():
            shutil.copy2(p, dst / name)
        else:
            missing.append(src)
    return f"{case}: archived to {dst}" + (f"  (missing: {', '.join(missing)})" if missing else "")


def table(runs: Path) -> None:
    rows = []
    for d in sorted(runs.iterdir()) if runs.exists() else []:
        r = d / "report.json"
        if not r.exists():
            rows.append((d.name, "-", "-", "-", "-", "no report"))
            continue
        j = json.loads(r.read_text(encoding="utf-8"))
        chars = sum(s.get("chars", 0) for s in j.get("scenes", []))
        ok = "OK" if 30 <= j.get("seconds", 0) <= 90 else "OUT OF RANGE"
        rows.append((d.name, f"{j.get('seconds', 0):.1f}", j.get("render_mode", "-"),
                     j.get("tts_rate", "-"), str(chars), ok))
    print(f"\n{'case':<6}{'sec':>7}  {'mode':<8}{'rate':<6}{'chars':>6}  status")
    for row in rows:
        print(f"{row[0]:<6}{row[1]:>7}  {row[2]:<8}{row[3]:<6}{row[4]:>6}  {row[5]}")
    print(f"{len(rows)} run(s) in {runs}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cases", nargs="*")
    ap.add_argument("--sandbox", default=None, help="explicit sandbox dir (use with one --case)")
    ap.add_argument("--case", default=None)
    ap.add_argument("--sandboxes", default=str(REPO.parent / "sandboxes"))
    ap.add_argument("--runs", default=str(REPO.parent / "runs"))
    args = ap.parse_args()
    runs = Path(args.runs).resolve()

    if args.sandbox:
        if not args.case:
            sys.exit("--sandbox needs --case")
        print(archive(Path(args.sandbox).resolve(), args.case, runs))
    for c in args.cases:
        print(archive(Path(args.sandboxes).resolve() / c, c, runs))
    table(runs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
