"""Evaluate deploy/release_gates.json for a target. Exit 0 only when every gate required for that target has status PASS.

    python deploy/ci/release_gates.py --target staging       # CI: informational (prints the table, exits 0/1)
    python deploy/ci/release_gates.py --target production    # the deploy workflow refuses to run unless this exits 0
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def evaluate(target: str, data: dict) -> tuple[bool, list[dict]]:
    rows = []
    ok = True
    for g in data["gates"]:
        if target not in g["requiredFor"]:
            continue
        status = g.get(f"{target}Status", g["status"])
        passed = str(status).startswith("PASS")
        ok &= passed
        rows.append({"id": g["id"], "status": status, "pass": passed, "title": g["title"]})
    return ok, rows


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", choices=("staging", "production"), required=True)
    a = ap.parse_args(argv)
    ok, rows = evaluate(a.target, json.loads((ROOT / "deploy" / "release_gates.json").read_text(encoding="utf-8")))
    for r in rows:
        print(f"{'PASS' if r['pass'] else 'BLOCK':5}  {r['id']:20}  {r['status']}")
    print(f"{a.target}: {'READY' if ok else 'NOT READY'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
