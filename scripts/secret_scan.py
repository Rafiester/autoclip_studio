"""Lightweight secret & sensitive-file scanner for pre-commit checks and local audits.

Usage:
  python scripts/secret_scan.py --staged        # Check Git staged files (pre-commit hook)
  python scripts/secret_scan.py --all           # Check all tracked & untracked non-ignored files
  python scripts/secret_scan.py --install-hook  # Install local .git/hooks/pre-commit
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Iterable


ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_FILE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|/)\.env(?:\..+)?$", re.IGNORECASE),
    re.compile(r"(?:^|/)(?:settings|dependency_state|credentials|publishing)\.json$", re.IGNORECASE),
    re.compile(r"\.(?:settings|publishing)\.json$", re.IGNORECASE),
    re.compile(r"\.(?:db|db-wal|db-shm|sqlite\d*|pem|key|pfx|p12|jks|keystore|mobileprovision|secret|secrets)$", re.IGNORECASE),
)

ALLOW_EXAMPLE_ENV = re.compile(r"(?:^|/)\.env\.example$", re.IGNORECASE)

SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("openai_or_provider_sk", re.compile(r"\bsk-(?:proj-|svcacct-|ant-)?[A-Za-z0-9\-_]{20,}\b")),
    ("facebook_token", re.compile(r"\bEAA[0-9A-Za-z]{20,}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[0-9A-Za-z_]{20,}|github_pat_[0-9A-Za-z_]{20,})\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("huggingface_token", re.compile(r"\bhf_[0-9A-Za-z]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    (
        "auth_header_literal",
        re.compile(
            r"(?i)(?:authorization\s*[:=]\s*(?:bearer|oauth)\s+[A-Za-z0-9._~+/=-]{16,}"
            r"|\b(?:bearer|oauth)\s+(?=[A-Za-z0-9._~+/=-]*[0-9._~+=])[A-Za-z0-9._~+/=-]{20,})"
        ),
    ),
    ("url_userinfo", re.compile(r"https?://[^/\s:@]+:[^/\s@]+@")),
    (
        "hardcoded_secret_assignment",
        re.compile(
            r"""(?i)\b(?:api_key|access_token|refresh_token|app_secret|client_secret|page_token)\s*[:=]\s*["'][A-Za-z0-9._~+/=-]{16,}["']"""
        ),
    ),
)

_SYNTHETIC_MARKERS = (
    "EXAMPLE", "DUMMY", "TEST", "REDACTED", "XXXX", "0000", "PLACEHOLDER",
    "SAMPLE", "FAKE", "INVALID", "MUST-BE-STRIPPED", "1234567890", "999999999999",
    "ABCDEF", "USER:PASS@", "HOST.TEST", "EXAMPLE.COM", "ALLOW-TEST",
)


@dataclass(frozen=True, slots=True)
class SecretFinding:
    path: str
    line: int
    rule: str
    fingerprint: str  # Never stores or prints the raw secret text.


def _is_forbidden_filename(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    if ALLOW_EXAMPLE_ENV.search(norm):
        return False
    return any(rx.search(norm) for rx in FORBIDDEN_FILE_PATTERNS)


def _is_synthetic_match(line: str, matched: str) -> bool:
    if "secret-scan: allow-test" in line:
        return True
    if "secret_scan.py" in line:
        return True
    combined = f"{matched} {line}".upper()
    return any(marker in combined for marker in _SYNTHETIC_MARKERS)


def scan_text(text: str, rel_path: str) -> list[SecretFinding]:
    """Scan UTF-8 text content for credential patterns without recording secret values."""
    findings: list[SecretFinding] = []
    norm = rel_path.replace("\\", "/")
    if norm == "scripts/secret_scan.py":
        return findings
    for lineno, line in enumerate(text.splitlines(), 1):
        for rule_name, pattern in SECRET_RULES:
            for match in pattern.finditer(line):
                matched = match.group(0)
                if _is_synthetic_match(line, matched):
                    continue
                fp = hashlib.sha256(matched.encode("utf-8", errors="ignore")).hexdigest()[:12]
                findings.append(SecretFinding(path=norm, line=lineno, rule=rule_name, fingerprint=fp))
    return findings


def scan_paths(rel_paths: Iterable[str], *, root: Path = ROOT, read_staged: bool = False) -> list[SecretFinding]:
    """Inspect given repo-relative paths for forbidden files or credential patterns."""
    findings: list[SecretFinding] = []
    for rel in rel_paths:
        norm = rel.replace("\\", "/")
        if not norm:
            continue
        if _is_forbidden_filename(norm):
            findings.append(SecretFinding(path=norm, line=0, rule="forbidden_sensitive_file", fingerprint="filename"))
            continue

        raw: bytes
        if read_staged:
            res = subprocess.run(["git", "show", f":{norm}"], cwd=root, capture_output=True)
            if res.returncode != 0:
                continue
            raw = res.stdout
        else:
            fp = root / rel
            if not fp.is_file() or fp.stat().st_size > 4_000_000:
                continue
            raw = fp.read_bytes()

        if b"\x00" in raw[:8192]:
            continue
        findings.extend(scan_text(raw.decode("utf-8", errors="replace"), norm))
    return findings


def _git_paths(args: list[str], root: Path) -> list[str]:
    res = subprocess.run(["git", *args], cwd=root, capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode("utf-8", errors="replace") or f"git {' '.join(args)} failed")
    return [item.decode("utf-8", errors="replace") for item in res.stdout.split(b"\x00") if item]


def install_pre_commit_hook(root: Path = ROOT) -> Path:
    hooks_dir = root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "pre-commit"
    hook_script = """#!/bin/sh
# AutoClip Studio lightweight secret scan before commits.
if [ -x "./runtime/venv/Scripts/python.exe" ]; then
  PY="./runtime/venv/Scripts/python.exe"
elif [ -x "./runtime/venv/bin/python" ]; then
  PY="./runtime/venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
else
  PY="python"
fi
exec "$PY" scripts/secret_scan.py --staged
"""
    hook_path.write_text(hook_script, encoding="utf-8", newline="\n")
    try:
        os.chmod(hook_path, 0o755)
    except OSError:
        pass
    return hook_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true", help="Scan staged Git index entries.")
    mode.add_argument("--all", action="store_true", help="Scan tracked and non-ignored untracked files.")
    mode.add_argument("--install-hook", action="store_true", help="Install local .git/hooks/pre-commit.")
    opts = parser.parse_args(argv)

    if opts.install_hook:
        installed = install_pre_commit_hook(ROOT)
        print(f"Installed pre-commit secret scanner at {installed}")
        return 0

    if opts.staged:
        paths = _git_paths(["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"], ROOT)
        findings = scan_paths(paths, root=ROOT, read_staged=True)
    else:
        paths = _git_paths(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], ROOT)
        findings = scan_paths(paths, root=ROOT, read_staged=False)

    if findings:
        print("SECRET SCAN FAILED — potential credentials or sensitive files detected:", file=sys.stderr)
        for item in findings:
            loc = f"{item.path}:{item.line}" if item.line else item.path
            print(f"  - {loc} [{item.rule}] (sha256:{item.fingerprint})", file=sys.stderr)
        print("Remove secrets or exclude sensitive files in .gitignore before committing.", file=sys.stderr)
        return 1

    print(f"Secret scan passed cleanly ({len(paths)} file(s) checked).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
