#!/usr/bin/env python3
"""check_release.py — pre-release checks for muse-operations-kit.

The checked set is exactly the published set: every file under the root
(except .git) must be recorded in manifest.json, and every recorded file
must exist with a matching checksum. Build artifacts (__pycache__, .pyc,
.DS_Store), symlinks, and unexpected binary/archive files are findings,
not silent skips.

Contamination scan runs over the raw bytes of every file, plus a decoded
pass for UTF-16 content. An optional denylist of literal strings (real
names, hosts, ids that must never appear) can be supplied with the
MUSE_KIT_DENYLIST environment variable pointing to a text file with one
literal per line; the denylist itself is never part of the kit. When the
variable is not set, the output says so ("denylist: not used"); when it
points to a missing file, that is a finding, not a silent pass.

Exit 0 = clean. Findings are printed as file:line:pattern.
"""
import base64
import hashlib
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent

ARTIFACT_NAMES = {"__pycache__", ".DS_Store"}
ARTIFACT_SUFFIXES = {".pyc", ".pyo"}
BINARY_SUFFIXES = {".zip", ".gz", ".tgz", ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".ico", ".woff", ".woff2"}
ALLOW_PAYLOAD_TOP = {"AGENTS.md", "MEMORY.md", "TOOLS.md", "PROACTIVE_PREFERENCES.md", "memory", "skills", "tools"}

PATTERNS = [
    ("private-key", re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY( BLOCK)?-----")),
    ("api-key", re.compile(rb"(?<![A-Za-z0-9])(sk-[A-Za-z0-9_-]{20,}|sk_(live|test)_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|gh[oprsu]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|xox[baprs]-[A-Za-z0-9-]{10,})")),
    ("jwt", re.compile(rb"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("chat-token", re.compile(rb"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{23,28}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}(?![A-Za-z0-9_-])")),
    ("password-assignment", re.compile(rb"(?i)(password|passwd|api[_-]?key|secret)\s*[:=]\s*[\"'][^\"'\n]{8,}[\"']")),
    ("ipv4", re.compile(rb"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("ipv6", re.compile(rb"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{1,4}:){2,7}[0-9A-Fa-f]{1,4}(?![0-9A-Fa-f:])")),
    ("ipv6-compressed", re.compile(rb"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{0,4}:){2,}[0-9A-Fa-f]{0,4}(?![0-9A-Fa-f:])")),
    ("email", re.compile(rb"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("email-fullwidth", "\uFF20".encode("utf-8")),  # fullwidth at-sign, escaped so the literal itself is not in this file
    ("phone-jp", re.compile(rb"(?<![0-9])0[0-9]{1,4}-[0-9]{1,4}-[0-9]{3,4}(?![0-9])|\+81[-\s]?[0-9]{1,4}[-\s]?[0-9]{1,4}[-\s]?[0-9]{3,4}")),
    ("long-id", re.compile(rb"(?<![0-9])[0-9]{17,20}(?![0-9])")),
    ("line-id", re.compile(rb"(?<![A-Za-z0-9])U[0-9a-f]{32}(?![0-9a-f])")),
    ("home-path", re.compile(rb"(/home/|/Users/)[^/\s`'\")]+")),
    ("home-path-bare", re.compile(rb"(?<![A-Za-z0-9])/home(?![A-Za-z0-9])")),
    ("tilde-path", re.compile(rb"(?<![A-Za-z0-9])~[A-Za-z0-9._-]+/")),
    ("win-path", re.compile(rb"(?i)[A-Za-z]:\\+Users\\+[^\\\s]+")),
    ("root-path", re.compile(rb"(?<![A-Za-z0-9])/root/")),
    ("tailnet-host", re.compile(rb"\.(local|ts\.net)\b")),
]
B64_CANDIDATE = re.compile(rb"[A-Za-z0-9+/]{40,}={0,2}")
B64_PREFIXES = (b"sk-", b"sk_live_", b"github_pat_", b"ghp_", b"AIza", b"-----BEGIN")
IP_OK = {b"127.0.0.1", b"0.0.0.0"}
EMAIL_OK_SUFFIX = (b"@example.com", b"@example.org", b"@example.net")


def iter_files():
    for dirpath, dirnames, filenames in os.walk(ROOT, followlinks=False):
        d = Path(dirpath)
        for name in list(dirnames):
            p = d / name
            if name == ".git":
                dirnames.remove(name)
                continue
            if p.is_symlink():
                yield ("symlink", p)
                dirnames.remove(name)
        for name in filenames:
            p = d / name
            if p.is_symlink():
                yield ("symlink", p)
            else:
                yield ("file", p)


def load_denylist():
    """Returns (status, literals). status: 'used' | 'not-used' | 'error: ...'.
    Matching is done on normalized forms: NFKC + casefold, and also with
    spaces and separators removed, so case/width/spacing variants of a
    listed literal are still caught."""
    path = os.environ.get("MUSE_KIT_DENYLIST")
    if not path:
        return ("not used", [])
    p = Path(path)
    if not p.exists():
        return (f"error: denylist file not found: {path}", [])
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return ("used", out)


def _norm_forms(s: str):
    n = unicodedata.normalize("NFKC", s).casefold()
    return (n, re.sub(r"[\s\-_./]+", "", n))


def pattern_def_lines():
    """Line numbers (1-based) of the pattern-definition lines inside this
    file: the PATTERNS block's tuple lines and its opening/closing lines.
    Only those lines of this one file are exempt from the scan — comments
    or anything else inside the block are scanned like any other line."""
    me = Path(__file__).resolve()
    try:
        lines = me.read_text(encoding="utf-8").splitlines()
    except Exception:
        return set()
    out = set()
    inside = False
    for i, line in enumerate(lines, 1):
        if line.startswith("PATTERNS = ["):
            inside = True
            out.add(i)
            continue
        if inside:
            if line.startswith("]"):
                out.add(i)
                break
            if re.match(r'^\s*\("', line):
                out.add(i)
    return out


DEF_LINES = pattern_def_lines()
MY_REL = "scripts/check_release.py"


def scan_bytes(rel: str, data: bytes, denylist, findings: list, label=""):
    lines = data.split(b"\n")
    for name, pat in PATTERNS:
        if isinstance(pat, bytes):
            idx = data.find(pat)
            if idx >= 0:
                line = data[:idx].count(b"\n") + 1
                findings.append(f"{rel}:{line}: contamination pattern {name}{label}")
            continue
        for m in pat.finditer(data):
            val = m.group(0)
            if name == "ipv4" and val in IP_OK:
                continue
            if name == "email" and val.endswith(EMAIL_OK_SUFFIX):
                continue
            if name == "ipv6-compressed" and (
                b"::" not in val or not any(c in b"0123456789abcdefABCDEF" for c in val)
            ):
                continue
            line_no = data[: m.start()].count(b"\n") + 1
            if rel == MY_REL and line_no in DEF_LINES:
                continue  # only the PATTERNS definitions in this file are exempt
            findings.append(f"{rel}:{line_no}: contamination pattern {name}{label}: {val[:40]!r}")
    for m in B64_CANDIDATE.finditer(data):
        try:
            decoded = base64.b64decode(m.group(0), validate=False)
        except Exception:
            continue
        if any(decoded.startswith(p) for p in B64_PREFIXES):
            line_no = data[: m.start()].count(b"\n") + 1
            findings.append(f"{rel}:{line_no}: contamination pattern base64-token{label}")
    if denylist:
        text = data.decode("utf-8", errors="ignore")
        text_forms = _norm_forms(text)
        for lit in denylist:
            lit_forms = _norm_forms(lit)
            if lit_forms[0] in text_forms[0] or (lit_forms[1] and lit_forms[1] in text_forms[1]):
                findings.append(f"{rel}:1: denylist literal{label}")


def main():
    findings = []
    deny_status, denylist = load_denylist()
    if deny_status.startswith("error:"):
        findings.append(deny_status[7:])

    entries = list(iter_files())
    actual = {}
    for kind, p in entries:
        rel = p.relative_to(ROOT).as_posix()
        if kind == "symlink":
            findings.append(f"{rel}: symlink in published set")
            continue
        if p.name in ARTIFACT_NAMES or p.suffix in ARTIFACT_SUFFIXES:
            findings.append(f"{rel}: build artifact in published set")
            continue
        if rel == "manifest.json":
            continue  # the index itself is not indexed
        if p.suffix.lower() in BINARY_SUFFIXES:
            findings.append(f"{rel}: binary/archive file not in allowlist")
        try:
            actual[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
        except Exception as e:
            findings.append(f"{rel}: unreadable: {e}")

    # 1. manifest identity
    mpath = ROOT / "manifest.json"
    if not mpath.exists():
        findings.append("manifest.json: missing")
        recorded = {}
    else:
        recorded = json.loads(mpath.read_text(encoding="utf-8")).get("files", {})
    for rel, want in recorded.items():
        if rel not in actual:
            findings.append(f"{rel}: recorded in manifest but missing")
        elif actual[rel] != want:
            findings.append(f"{rel}: checksum mismatch with manifest")
    for rel in actual:
        if rel not in recorded:
            findings.append(f"{rel}: not recorded in manifest")

    # 2. contamination + links, per-file isolated
    link_re = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
    for kind, p in entries:
        if kind != "file":
            continue
        rel = p.relative_to(ROOT).as_posix()
        try:
            data = p.read_bytes()
            scan_bytes(rel, data, denylist, findings)
            if b"\x00" in data[:8192]:
                try:
                    text = data.decode("utf-16")
                    scan_bytes(rel, text.encode("utf-8"), denylist, findings, label=" (utf-16)")
                except Exception:
                    findings.append(f"{rel}: binary content with NUL bytes, not scannable as text")
            if p.suffix == ".md":
                text = data.decode("utf-8", errors="replace")
                for m in link_re.finditer(text):
                    url = m.group(1).split("#")[0].strip()
                    if not url or "://" in url or url.startswith("mailto:"):
                        continue
                    target = (p.parent / url).resolve()
                    try:
                        target.relative_to(ROOT)
                    except ValueError:
                        findings.append(f"{rel}: relative link escapes the kit: {url}")
                        continue
                    if not target.exists():
                        findings.append(f"{rel}: broken relative link: {url}")
        except Exception as e:
            findings.append(f"{rel}: scan failed: {e}")

    # 3. payload allowlist
    payload = ROOT / "payload"
    if payload.exists():
        for child in payload.iterdir():
            if child.name not in ALLOW_PAYLOAD_TOP:
                findings.append(f"payload/{child.name}: not in allowlist")

    # 4. skill metadata
    skills_dir = payload / "skills"
    if skills_dir.exists():
        for skill in skills_dir.iterdir():
            f = skill / "SKILL.md"
            if not f.exists():
                findings.append(f"payload/skills/{skill.name}: SKILL.md missing")
                continue
            head = f.read_text(encoding="utf-8", errors="replace")[:500]
            m = re.search(r"^name:\s*(\S+)", head, re.M)
            if not m or m.group(1) != skill.name:
                findings.append(f"payload/skills/{skill.name}: frontmatter name mismatch")

    if findings:
        print("NG — release check findings:")
        for f in findings:
            print(" -", f)
        print(f"denylist: {deny_status}")
        return 1
    print(f"OK — release check clean ({len(actual)} files)")
    print(f"denylist: {deny_status}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
