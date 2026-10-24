"""Secret scanner for CI and pre-deploy checks (standard library only).

    python deploy/ci/secret_scan.py            # scans tracked files (git ls-files) or, outside git, the working tree minus EXCLUDED
    python deploy/ci/secret_scan.py PATH ...   # scans only these files/directories

Flags high-confidence credential formats (Stripe, Google OAuth, AWS, OpenAI, SendGrid, Resend, Postmark-style UUID tokens next to a
key name, private keys) and KEY=value assignments of secret-named variables. Values that are obviously fake (very low character
variety, placeholders such as REPLACE_ME / example / changeme) are ignored. Matches are printed as file:line:rule with the value
MASKED; the secret itself is never echoed. Exit code 1 when anything is found.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

RULES: list[tuple[str, re.Pattern[str]]] = [
    ("stripe-key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}")),
    ("stripe-webhook-secret", re.compile(r"\bwhsec_[A-Za-z0-9]{16,}")),
    ("google-client-secret", re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}")),
    ("google-access-token", re.compile(r"\bya29\.[A-Za-z0-9_-]{20,}")),
    ("google-refresh-token", re.compile(r"\b1//0[A-Za-z0-9_-]{30,}")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}")),
    ("sendgrid-key", re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}")),
    ("resend-key", re.compile(r"\bre_[A-Za-z0-9]{8,}_[A-Za-z0-9]{16,}")),
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("secret-assignment", re.compile(r"(?i)\b([A-Z0-9_]*(?:SECRET|PASSWORD|TOKEN|PRIVATE_KEY|API_KEY|ENCRYPTION_KEY|ACCESS_KEY)[A-Z0-9_]*)\s*[:=]\s*['\"]?([A-Za-z0-9/+=_.:-]{20,})")),
]
PLACEHOLDER = re.compile(r"(?i)(replace|change|example|placeholder|your[-_]|xxxx|dummy|fake|redacted|\$\{|<|>|\*\*\*)")
EXCLUDED_DIRS = {".git", ".venv", "venv", "node_modules", "dist", "__pycache__", "backups", "projects", "secrets", "logs", "videos", "audio",
                 "approved", "thumbnails", "models", "queue", ".pytest_cache", "saas-work", "staging-data"}
EXCLUDED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".wav", ".mp3", ".onnx", ".bin", ".pt", ".zip", ".db", ".sqlite", ".ico",
                     ".ttf", ".otf", ".woff", ".woff2", ".pdf", ".lock"}
SKIP_FILES = {"package-lock.json"}


CODE_REF = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_]")   # settings.x / self.platform.y: a reference in code, not a value


def fake_value(value: str) -> bool:
    if CODE_REF.match(value):
        return True
    core = re.sub(r"^(sk|rk)_(live|test)_|^whsec_|^GOCSPX-|^ya29\.|^re_|^SG\.", "", value)
    return bool(PLACEHOLDER.search(value)) or len(set(core)) < 8


def tracked_files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
        return [root / p for p in out.stdout.decode().split("\0") if p]
    except (OSError, subprocess.CalledProcessError):   # not a git checkout: walk the tree like git would (honours .gitignore folders)
        ignored = gitignored_dirs(root)
        return [p for p in root.rglob("*") if p.is_file() and not (set(p.relative_to(root).parts) & EXCLUDED_DIRS)
                and not any(p.relative_to(root).as_posix().startswith(d) for d in ignored)
                and not (p.name.startswith(".env") and not p.name.endswith(".example"))]


def gitignored_dirs(root: Path) -> list[str]:
    """Directory entries of .gitignore ('path/' lines) as path prefixes; enough for the fallback walk."""
    gi = root / ".gitignore"
    if not gi.is_file():
        return []
    return [line.strip().lstrip("/") for line in gi.read_text(encoding="utf-8").splitlines()
            if line.strip().endswith("/") and not line.strip().startswith(("#", "!"))]


def scan_file(path: Path) -> list[tuple[int, str, str]]:
    if path.suffix.lower() in EXCLUDED_SUFFIXES or path.name in SKIP_FILES:
        return []
    try:
        if path.stat().st_size > 2_000_000:
            return []
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        if "secret-scan: allow" in line:
            continue
        for rule, rx in RULES:
            for m in rx.finditer(line):
                value = m.group(2) if rule == "secret-assignment" else m.group(0)
                if rule != "private-key" and fake_value(value):
                    continue
                hits.append((n, rule, value[:4] + "…" + f"({len(value)} chars)"))
    return hits


def main(argv: list[str]) -> int:
    root = Path.cwd()
    targets = [Path(a) for a in argv] or tracked_files(root)
    files: list[Path] = []
    for t in targets:
        files += [p for p in t.rglob("*") if p.is_file()] if t.is_dir() else [t]
    found = 0
    for f in files:
        for line, rule, masked in scan_file(f):
            print(f"{f}:{line}: {rule}: {masked}")
            found += 1
    print(f"secret scan: {len(files)} files, {found} finding(s)")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
