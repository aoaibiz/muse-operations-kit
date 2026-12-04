#!/usr/bin/env python3
"""make_manifest.py — regenerate manifest.json from the current tree.

The manifest records every published file (all files under the kit root
except .git, build artifacts, and manifest.json itself) with its SHA256.
Run this after any edit, before check_release.py.
"""
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__"}
SKIP_SUFFIXES = {".pyc", ".pyo"}


def main():
    files = {}
    for p in sorted(ROOT.rglob("*")):
        if p.is_dir() or p.is_symlink():
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.suffix in SKIP_SUFFIXES:
            continue
        rel = p.relative_to(ROOT).as_posix()
        if rel == "manifest.json":
            continue
        files[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    version = "0.1.0"
    mpath = ROOT / "manifest.json"
    if mpath.exists():
        try:
            version = json.loads(mpath.read_text(encoding="utf-8")).get("version", version)
        except Exception:
            pass
    mpath.write_text(json.dumps({"version": version, "files": files}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"manifest regenerated: {len(files)} files, version {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
