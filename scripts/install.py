#!/usr/bin/env python3
"""muse-operations-kit installer.

plan / apply / verify / rollback / recover

Safety design:
- The install record (state.json, including its history) and the journal are
  never trusted blindly. Before rollback or recover writes anything, every
  record is validated: keys must be one of the known target names, modes and
  flags must have the exact expected shapes, backup paths must match the one
  generated shape, resolve inside the backup root, exist, and match the
  checksum recorded when the backup was made. Any mismatch stops with
  E_STATE before a single write.
- Rollback only touches what the kit can prove is still exactly what the kit
  last placed. Standing files installed as templates were never written by
  the kit, so rollback never touches them. Marker blocks are removed from
  the current file (edits outside the block are preserved); whole files are
  restored only when their current bytes still match the kit's placement.
  Anything else stops with E_CONFLICT and nothing is written.
- Symlinks are never followed, including inside the management folders.
  Writes that replace a file go through a temporary file + rename, so
  hardlinks are never written through.
- apply is write-ahead: all backups are made and the journal is written and
  fsynced before the first target file is touched. If a journal is left
  behind, the next apply stops and asks for recover first. recover takes
  the lock, and if the journal's stamp matches the finished state, the
  apply had completed and only the journal is cleared.
- The lock is created atomically (a prepared file linked into place), so a
  half-written lock is never visible. Stale locks are cleared only when the
  recorded pid is dead and the lock is not fresh; recover can force-clear.
- Errors are structured JSON (error + stage + detail). No tracebacks.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import time
from pathlib import Path

KIT_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR_NAME = ".muse-ops-kit"
BACKUP_DIR_NAME = ".muse-ops-kit-backup"

# payload relative path -> (target relative path, kind)
# kind: standing = copy if absent, template-only if present
#       doc      = copy if absent, marker-block append if present
#       strict   = copy if absent, ok if identical, conflict if different
ENTRIES = [
    ("AGENTS.md", "AGENTS.md", "standing"),
    ("MEMORY.md", "MEMORY.md", "standing"),
    ("TOOLS.md", "TOOLS.md", "standing"),
    ("PROACTIVE_PREFERENCES.md", "PROACTIVE_PREFERENCES.md", "standing"),
    ("memory/scenes/work-rules.md", "memory/scenes/work-rules.md", "doc"),
    ("memory/scenes/tools-machines.md", "memory/scenes/tools-machines.md", "doc"),
    ("memory/open-items.md", "memory/open-items.md", "doc"),
    ("memory/closed-items.md", "memory/closed-items.md", "doc"),
    ("skills/cross-family-audit/SKILL.md", "workspace/custom-skills/cross-family-audit/SKILL.md", "strict"),
    ("skills/core-split-migration/SKILL.md", "workspace/custom-skills/core-split-migration/SKILL.md", "strict"),
    ("tools/said-check.sh", "tools/said-check.sh", "strict"),
    ("tools/said-mark.sh", "tools/said-mark.sh", "strict"),
    ("tools/report-gate.sh", "tools/report-gate.sh", "strict"),
    ("tools/delivery-check.sh", "tools/delivery-check.sh", "strict"),
    ("tools/core-size-check.sh", "tools/core-size-check.sh", "strict"),
    ("tools/stall-watch.sh", "tools/stall-watch.sh", "strict"),
]
ALLOWED_TARGETS = {t for _, t, _ in ENTRIES}
STANDING_TARGETS = {t for _p, t, k in ENTRIES if k == "standing"}
SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class KitError(Exception):
    def __init__(self, code, stage, detail):
        super().__init__(detail)
        self.code = code
        self.stage = stage
        self.detail = detail


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def block_markers(rel: str):
    return (f"<!-- muse-operations-kit:begin {rel} -->", f"<!-- muse-operations-kit:end {rel} -->")


def block_markers_b(rel: str):
    begin, end = block_markers(rel)
    return begin.encode("utf-8"), end.encode("utf-8")


def extract_block(data: bytes, rel: str):
    """Split file bytes around the marker block.
    Returns (pre, inner, post) or None when the markers are absent/unpaired.
    All block surgery is done on bytes so user content outside the block
    (CRLF, non-UTF-8 bytes) is preserved exactly."""
    begin, end = block_markers_b(rel)
    if data.count(begin) != 1 or data.count(end) != 1:
        return None
    pre, rest = data.split(begin, 1)
    inner, post = rest.split(end, 1)
    if inner.startswith(b"\n"):
        inner = inner[1:]
    if post.startswith(b"\n"):
        post = post[1:]
    return pre, inner, post


def build_block(payload_bytes: bytes, rel: str) -> bytes:
    begin, end = block_markers_b(rel)
    return begin + b"\n" + payload_bytes + end + b"\n"


def no_dup_object(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"duplicate key: {k}")
        obj[k] = v
    return obj


def load_json_strict(path: Path, code: str, stage: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=no_dup_object)
    except Exception as e:
        raise KitError(code, stage, f"{path.name} unreadable or invalid: {e}")


# ---------------------------------------------------------------- manifest
def load_manifest() -> dict:
    mpath = KIT_ROOT / "manifest.json"
    if not mpath.exists():
        raise KitError("E_CHECKSUM", "plan", "manifest.json not found in kit")
    manifest = load_json_strict(mpath, "E_CHECKSUM", "plan")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise KitError("E_CHECKSUM", "plan", "manifest files is not an object")
    for key in files:
        if not isinstance(key, str) or key.startswith("/") or ".." in Path(key).parts:
            raise KitError("E_CHECKSUM", "plan", f"unsafe path in manifest: {key!r}")
    return manifest


def check_payload_checksums(manifest: dict):
    files = manifest.get("files", {})
    for payload_rel, _, _ in ENTRIES:
        key = f"payload/{payload_rel}"
        want = files.get(key)
        if want is None:
            raise KitError("E_CHECKSUM", "plan", f"payload not in manifest: {key}")
        src = KIT_ROOT / "payload" / payload_rel
        if not src.exists():
            raise KitError("E_CHECKSUM", "plan", f"payload missing: {payload_rel}")
        if sha256_file(src) != want:
            raise KitError("E_CHECKSUM", "plan", f"checksum mismatch: {key}")


# ------------------------------------------------------------------- paths
def assert_no_links_under(base: Path, rel: str, stage: str):
    """Refuse if any existing component of base/rel is a symlink."""
    cur = base
    for part in Path(rel).parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return
        if stat.S_ISLNK(st.st_mode):
            raise KitError("E_TARGET", stage, f"symlink in path: {rel}")


def check_management_dirs(target: Path, stage: str):
    for name in (STATE_DIR_NAME, BACKUP_DIR_NAME):
        p = target / name
        if os.path.islink(p):
            raise KitError("E_TARGET", stage, f"management folder is a symlink: {name}")
    sd = state_dir(target)
    if sd.exists():
        assert_no_links_under(target, f"{STATE_DIR_NAME}/templates", stage)


def state_dir(target: Path) -> Path:
    return target / STATE_DIR_NAME


def state_path(target: Path) -> Path:
    return state_dir(target) / "state.json"


def journal_path(target: Path) -> Path:
    return state_dir(target) / "journal.json"


def atomic_write_json(path: Path, obj: dict, fsync: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            if fsync:
                f.flush()
                os.fsync(f.fileno())
        os.replace(tmp, path)
        if fsync:
            try:
                dfd = os.open(path.parent, os.O_RDONLY)
                os.fsync(dfd)
                os.close(dfd)
            except OSError:
                pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------- state
def validate_record(rel, rec, stage: str):
    if rel not in ALLOWED_TARGETS:
        raise KitError("E_STATE", stage, f"unexpected path in state: {rel!r}")
    if not isinstance(rec, dict):
        raise KitError("E_STATE", stage, f"record is not an object: {rel}")
    if rec.get("mode") not in ("copy", "block", "template"):
        raise KitError("E_STATE", stage, f"bad mode in state: {rel}")
    if rec.get("mode") == "template" and rel not in STANDING_TARGETS:
        raise KitError("E_STATE", stage, f"template record for a non-standing target: {rel}")
    if "sep_added" in rec and not isinstance(rec.get("sep_added"), bool):
        raise KitError("E_STATE", stage, f"bad sep_added in state: {rel}")
    if not isinstance(rec.get("existed_before"), bool):
        raise KitError("E_STATE", stage, f"bad existed_before in state: {rel}")
    for field in ("installed_sha256", "payload_sha256", "backup_sha256"):
        v = rec.get(field)
        if v is not None and not (isinstance(v, str) and SHA_RE.match(v)):
            raise KitError("E_STATE", stage, f"bad {field} in state: {rel}")
    if "orig_mode" in rec:
        # rollback takes the mode from the backup file itself, never from
        # this field; a value that grants special or group/other-write
        # bits is a tamper sign and stops everything
        v = rec["orig_mode"]
        try:
            mode_val = int(v, 8) if isinstance(v, str) and v.startswith("0o") else int(v)
        except (TypeError, ValueError):
            raise KitError("E_STATE", stage, f"bad orig_mode in state: {rel}")
        if mode_val < 0 or mode_val > 0o777 or mode_val & 0o022:
            raise KitError("E_STATE", stage, f"unsafe orig_mode in state: {rel}")
    backup = rec.get("backup")
    if backup is not None:
        if not isinstance(backup, str) or not backup.startswith(f"{BACKUP_DIR_NAME}/"):
            raise KitError("E_STATE", stage, f"bad backup path in state: {rel}")
        parts = backup[len(BACKUP_DIR_NAME) + 1:].split("/")
        if len(parts) < 2 or parts[1:] != rel.split("/") or ".." in parts:
            raise KitError("E_STATE", stage, f"bad backup path in state: {rel}")
        if not (isinstance(rec.get("backup_sha256"), str) and SHA_RE.match(rec["backup_sha256"])):
            raise KitError("E_STATE", stage, f"backup without checksum in state: {rel}")
    elif rec.get("existed_before"):
        raise KitError("E_STATE", stage, f"existed_before without backup: {rel}")


def validate_state(state, stage: str):
    if not isinstance(state, dict):
        raise KitError("E_STATE", stage, "state is not an object")
    files = state.get("files")
    if not isinstance(files, dict):
        raise KitError("E_STATE", stage, "state.files is not an object")
    for rel, rec in files.items():
        validate_record(rel, rec, stage)
    history = state.get("history", [])
    if not isinstance(history, list):
        raise KitError("E_STATE", stage, "state.history is not a list")
    for entry in history:
        if not isinstance(entry, dict) or not isinstance(entry.get("records"), dict):
            raise KitError("E_STATE", stage, "bad history entry in state")
        for rel, rec in entry["records"].items():
            validate_record(rel, rec, stage)
    return state


def load_state(target: Path, stage: str):
    sp = state_path(target)
    if not sp.exists():
        return None
    return validate_state(load_json_strict(sp, "E_STATE", stage), stage)


def latest_records(state: dict) -> dict:
    history = state.get("history") or []
    if history:
        return history[-1].get("records", {})
    return state.get("files", {})


def check_backup(target: Path, rel: str, rec: dict, stage: str):
    """Verify one record's backup: containment, existence, checksum."""
    backup = rec.get("backup")
    if not backup:
        return
    bpath = target / backup
    real = os.path.realpath(bpath)
    root_real = os.path.realpath(target / BACKUP_DIR_NAME)
    if not (real == root_real or real.startswith(root_real + os.sep)):
        raise KitError("E_STATE", stage, f"backup escapes backup root: {rel}")
    if os.path.islink(bpath) or not bpath.exists():
        raise KitError("E_STATE", stage, f"backup file missing: {rel}")
    want = rec.get("backup_sha256")
    if want and sha256_file(bpath) != want:
        raise KitError("E_STATE", stage, f"backup content changed: {rel}")


# -------------------------------------------------------------------- lock
def pid_alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) is not a liveness check on Windows. Ask the
        # kernel directly: open the process and read its exit code.
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True  # cannot tell: stay conservative
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_lock(lock: Path):
    try:
        return json.loads(lock.read_text(encoding="utf-8"))
    except Exception:
        return None


def acquire_lock(target: Path, stage: str):
    sd = state_dir(target)
    sd.mkdir(parents=True, exist_ok=True)
    lock = sd / "lock"
    token = secrets.token_hex(6)
    fd, tmp = tempfile.mkstemp(dir=str(sd), prefix=".lock-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "time": time.time(), "token": token}, f)
    try:
        for _ in range(3):
            try:
                os.link(tmp, lock)
                return lock, token
            except FileExistsError:
                info = _read_lock(lock)
                pid = info.get("pid") if info else None
                try:
                    age = time.time() - float(info.get("time", 0)) if info else 999999
                except (TypeError, ValueError):
                    age = 999999
                if age < -300:
                    age = 999999  # a future-dated lock counts as old, not fresh
                if pid_alive(pid) and age < 3600:
                    raise KitError("E_LOCK", stage, f"another process holds the lock (pid {pid})")
                if pid_alive(pid):
                    raise KitError("E_LOCK", stage, f"lock held for {int(age)}s by live pid {pid}; if it is stuck, run recover --force-unlock")
                if age < 60:
                    raise KitError("E_LOCK", stage, "a lock was just created; retry shortly")
                aside = sd / f".lock-stale-{secrets.token_hex(4)}"
                try:
                    os.replace(lock, aside)
                except FileNotFoundError:
                    continue
                moved = _read_lock(aside)
                if moved == info:
                    aside.unlink(missing_ok=True)
                    continue
                try:
                    os.link(aside, lock)
                except FileExistsError:
                    pass
                aside.unlink(missing_ok=True)
                raise KitError("E_LOCK", stage, "lock changed while clearing; retry")
        raise KitError("E_LOCK", stage, "could not acquire lock")
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def release_lock(lock: Path, token: str = None):
    # only remove the lock if it is still ours (same token)
    if token is not None:
        info = _read_lock(lock)
        if not info or info.get("token") != token:
            return
    try:
        lock.unlink()
    except FileNotFoundError:
        pass


# -------------------------------------------------------------------- plan
def _parents_of(target: Path, rel: str):
    cur = target
    out = []
    for part in Path(rel).parts[:-1]:
        cur = cur / part
        out.append(cur)
    return out


def _action_for_recorded(rec: dict, dst: Path, target_rel: str) -> str:
    mode = rec.get("mode")
    if mode == "template":
        return "template-only"
    if mode == "copy":
        return "copy" if sha256_file(dst) == rec.get("installed_sha256") else "modified"
    if mode == "block":
        parts = extract_block(dst.read_bytes(), target_rel)
        if parts is None:
            return "modified"
        if sha256_bytes(parts[1]) != rec.get("payload_sha256"):
            return "modified"
        return "block-update"
    return "modified"


def build_plan(target: Path, stage: str = "plan"):
    manifest = load_manifest()
    check_payload_checksums(manifest)
    if not target.exists() or not target.is_dir():
        raise KitError("E_TARGET", stage, f"target is not a folder: {target}")
    check_management_dirs(target, stage)
    if stage in ("plan", "apply") and journal_path(target).exists():
        raise KitError("E_STATE", stage, "an interrupted apply is recorded; run recover first")
    state = load_state(target, stage) or {"files": {}}
    recorded = latest_records(state)
    plan = []
    for payload_rel, target_rel, kind in ENTRIES:
        src = KIT_ROOT / "payload" / payload_rel
        payload_bytes = src.read_bytes()
        dst = target / target_rel
        rec = recorded.get(target_rel)
        if os.path.islink(dst) or any(os.path.islink(p) for p in _parents_of(target, target_rel)):
            action = "link"
        elif dst.exists() and kind == "doc" and os.lstat(dst).st_nlink > 1:
            action = "conflict"  # block edits refuse hardlinked files; say so in the plan
        elif not dst.exists():
            action = "copy"
        elif rec is not None:
            action = _action_for_recorded(rec, dst, target_rel)
        elif sha256_bytes(payload_bytes) == sha256_file(dst):
            action = "copy"
        elif kind == "standing":
            action = "template-only"
        elif kind == "strict":
            action = "conflict"
        else:
            parts = extract_block(dst.read_bytes(), target_rel)
            if parts is not None:
                # markers the kit did not place: the inner text is the
                # user's own unless it is exactly the payload
                action = "block-update" if sha256_bytes(parts[1]) == sha256_bytes(payload_bytes) else "conflict"
            elif block_markers_b(target_rel)[0] in dst.read_bytes():
                action = "conflict"  # unpaired markers
            else:
                action = "block"
        plan.append({"payload": payload_rel, "target": target_rel, "kind": kind, "action": action})
    return plan


def cmd_plan(args):
    plan = build_plan(Path(args.target))
    print(json.dumps({"plan": plan}, ensure_ascii=False, indent=2))
    return 0


# ------------------------------------------------------------------- apply
def current_umask() -> int:
    m = os.umask(0)
    os.umask(m)
    return m


def make_backup(target: Path, target_rel: str, backup_root: Path):
    src = target / target_rel
    rel_dst = backup_root / target_rel
    rel_dst.parent.mkdir(parents=True, exist_ok=True)
    data = src.read_bytes()
    fd = os.open(rel_dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.chmod(rel_dst, stat.S_IMODE(os.lstat(src).st_mode))
    return rel_dst.relative_to(target).as_posix(), sha256_bytes(data)


def make_backup_bytes(backup_root: Path, target_rel: str, data: bytes, mode: int, suffix: str = ""):
    rel_dst = backup_root / (target_rel + suffix)
    rel_dst.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(rel_dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.chmod(rel_dst, mode)
    return rel_dst


def apply_write(target: Path, item: dict, payload_bytes: bytes, backup_rel, backup_sha):
    target_rel, action = item["target"], item["action"]
    dst = target / target_rel
    existed = backup_rel is not None
    if action == "template-only":
        tdst = state_dir(target) / "templates" / target_rel
        assert_no_links_under(state_dir(target), f"templates/{target_rel}", "apply")
        atomic_write_bytes(tdst, payload_bytes)
        return {"mode": "template", "existed_before": True,
                "payload_sha256": sha256_bytes(payload_bytes),
                "backup": backup_rel, "backup_sha256": backup_sha}
    if action == "copy":
        dst.parent.mkdir(parents=True, exist_ok=True)
        keep_mode = stat.S_IMODE(os.lstat(dst).st_mode) if dst.exists() else None
        atomic_write_bytes(dst, payload_bytes)
        if keep_mode is not None:
            dst.chmod(keep_mode)
        elif target_rel.endswith(".sh"):
            dst.chmod(0o755 & ~current_umask())
        return {"mode": "copy", "installed_sha256": sha256_bytes(payload_bytes),
                "existed_before": existed, "backup": backup_rel, "backup_sha256": backup_sha}
    if action in ("block", "block-update"):
        st = os.lstat(dst)
        if st.st_nlink > 1:
            raise KitError("E_CONFLICT", "apply", f"file has multiple links, refusing in-place edit: {target_rel}")
        data = dst.read_bytes()
        begin_b, _ = block_markers_b(target_rel)
        parts = extract_block(data, target_rel)
        block = build_block(payload_bytes, target_rel)
        if parts is not None:
            pre, _inner, post = parts
            new_data = pre + block + post
            sep_added = bool(item.get("sep_prev"))
        else:
            if begin_b in data:
                raise KitError("E_CONFLICT", "apply", f"unpaired marker in file: {target_rel}")
            sep = b"" if data == b"" or data.endswith(b"\n") else b"\n"
            new_data = data + sep + block
            sep_added = sep == b"\n"
        keep_mode = stat.S_IMODE(os.lstat(dst).st_mode)
        atomic_write_bytes(dst, new_data)
        dst.chmod(keep_mode)
        return {"mode": "block", "installed_sha256": sha256_bytes(new_data),
                "payload_sha256": sha256_bytes(payload_bytes), "sep_added": sep_added,
                "existed_before": existed, "backup": backup_rel, "backup_sha256": backup_sha}
    raise KitError("E_CONFLICT", "apply", f"cannot apply action {action}: {target_rel}")


def cmd_apply(args):
    target = Path(args.target)
    if not target.exists() or not target.is_dir():
        raise KitError("E_TARGET", "apply", f"target is not a folder: {target}")
    check_management_dirs(target, "apply")
    lock, token = acquire_lock(target, "apply")
    skipped = []
    journal = None
    try:
        plan = build_plan(target, "apply")
        for item in plan:
            if item["action"] == "link":
                raise KitError("E_TARGET", "apply", f"symlink in path: {item['target']}")
            if item["action"] == "conflict":
                raise KitError("E_CONFLICT", "apply", f"existing file differs and was not installed by the kit: {item['target']}")
        state = load_state(target, "apply") or {"version": 3, "files": {}, "history": []}
        latest = latest_records(state)
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}-{secrets.token_hex(3)}"
        backup_root = target / BACKUP_DIR_NAME / stamp
        backup_root.mkdir(parents=True, exist_ok=False)
        active = [i for i in plan if i["action"] != "modified"]
        backups = {}
        template_backups = {}
        for item in active:
            dst = target / item["target"]
            if dst.exists():
                backups[item["target"]] = make_backup(target, item["target"], backup_root)
            if item["action"] == "template-only":
                tdst = state_dir(target) / "templates" / item["target"]
                if tdst.exists():
                    data = tdst.read_bytes()
                    p = make_backup_bytes(backup_root, item["target"], data,
                                          stat.S_IMODE(os.lstat(tdst).st_mode), suffix=".template-copy")
                    template_backups[item["target"]] = (p.relative_to(target).as_posix(), sha256_bytes(data))
        journal_items = []
        for item in active:
            b = backups.get(item["target"])
            tb = template_backups.get(item["target"])
            prev = latest.get(item["target"]) or {}
            if item["action"] == "block":
                cur = (target / item["target"]).read_bytes()
                sep_added = not (cur == b"" or cur.endswith(b"\n"))
            else:
                sep_added = bool(prev.get("sep_added"))
            journal_items.append({
                "target": item["target"], "action": item["action"],
                "existed_before": b is not None,
                "backup": b[0] if b else None,
                "backup_sha256": b[1] if b else None,
                "template_backup": tb[0] if tb else None,
                "template_backup_sha256": tb[1] if tb else None,
                "sep_added": sep_added,
                "payload_sha256": sha256_file(KIT_ROOT / "payload" / item["payload"]),
            })
        journal = {"stamp": stamp, "backup": backup_root.relative_to(target).as_posix(),
                   "items": journal_items}
        atomic_write_json(journal_path(target), journal, fsync=True)
        first_records = dict(state.get("files", {}))
        new_records = {}
        try:
            for item in plan:
                if item["action"] == "modified":
                    skipped.append(item["target"])
                    if item["target"] in latest:
                        new_records[item["target"]] = latest[item["target"]]
                    continue
                item["sep_prev"] = bool((latest.get(item["target"]) or {}).get("sep_added"))
                b = backups.get(item["target"])
                rec = apply_write(target, item, (KIT_ROOT / "payload" / item["payload"]).read_bytes(),
                                  b[0] if b else None, b[1] if b else None)
                new_records[item["target"]] = rec
                if item["target"] not in first_records:
                    first_records[item["target"]] = rec
            state["files"] = first_records
            state.setdefault("history", []).append(
                {"stamp": stamp, "backup": backup_root.relative_to(target).as_posix(), "records": new_records})
            state["last_stamp"] = stamp
            state["last_backup"] = backup_root.relative_to(target).as_posix()
            atomic_write_json(state_path(target), state, fsync=True)
            journal_path(target).unlink(missing_ok=True)
        except BaseException as orig_exc:
            # roll the interrupted apply back right here, while the
            # journal is complete, so no half-written state is left behind
            try:
                done_state = None
                if state_path(target).exists():
                    try:
                        done_state = load_state(target, "apply")
                    except KitError:
                        done_state = None
                if done_state is not None and done_state.get("last_stamp") == stamp:
                    journal_path(target).unlink(missing_ok=True)  # apply had completed
                else:
                    _restored, left = rollback_from_journal(target, journal, "apply")
                    journal_path(target).unlink(missing_ok=True)
                    if left:
                        raise KitError("E_CONFLICT", "apply",
                                       f"apply failed ({orig_exc}); rolled back, but these files "
                                       f"were changed by someone else and left in place: {', '.join(left)}")
            except KitError:
                raise
            except Exception:
                pass
            raise
    finally:
        release_lock(lock, token)
    print(json.dumps({"applied": len(plan) - len(skipped), "skipped_modified": skipped,
                      "backup": state["last_backup"]}, ensure_ascii=False))
    return 0


# ------------------------------------------------------------------ verify
def verify_one(target: Path, target_rel: str, rec) -> str:
    if rec is None:
        return "no-record"
    if rec["mode"] == "template":
        assert_no_links_under(state_dir(target), f"templates/{target_rel}", "verify")
        tdst = state_dir(target) / "templates" / target_rel
        if not tdst.exists():
            return "missing"
        return "ok" if sha256_file(tdst) == rec["payload_sha256"] else "modified"
    dst = target / target_rel
    if not dst.exists():
        return "missing"
    if rec["mode"] == "copy":
        if sha256_file(dst) != rec["installed_sha256"]:
            return "modified"
        if os.name != "nt" and target_rel.endswith(".sh") and not (os.lstat(dst).st_mode & 0o111):
            return "not-executable"
        return "ok"
    parts = extract_block(dst.read_bytes(), target_rel)
    if parts is None:
        return "block-missing"
    return "ok" if sha256_bytes(parts[1]) == rec["payload_sha256"] else "block-modified"


def cmd_verify(args):
    target = Path(args.target)
    manifest = load_manifest()
    check_payload_checksums(manifest)
    state = load_state(target, "verify")
    if state is None:
        raise KitError("E_STATE", "verify", "no install record found")
    current = latest_records(state)
    results = {}
    bad = 0
    for _, target_rel, _ in ENTRIES:
        st = verify_one(target, target_rel, current.get(target_rel))
        results[target_rel] = st
        if st != "ok":
            bad += 1
    print(json.dumps({"verify": results, "problems": bad}, ensure_ascii=False, indent=2))
    return 0 if bad == 0 else 1


# ---------------------------------------------------------------- rollback
def plan_rollback(target: Path, state: dict, stage: str):
    """Verify everything and compute the steps. Nothing is written here.
    Files the user changed after install are never touched: they are left
    in place and reported, while everything else is rolled back."""
    first = state.get("files", {})
    latest = latest_records(state)
    steps = []
    for target_rel, frec in first.items():
        lrec = latest.get(target_rel, frec)
        dst = target / target_rel
        assert_no_links_under(target, target_rel, stage)
        if frec["mode"] == "template" and lrec["mode"] == "template":
            assert_no_links_under(state_dir(target), f"templates/{target_rel}", stage)
            tdst = state_dir(target) / "templates" / target_rel
            if tdst.exists() and sha256_file(tdst) == lrec.get("payload_sha256"):
                steps.append((target_rel, "remove-template", None))
            elif tdst.exists():
                steps.append((target_rel, "leave-modified-template", None))
            continue
        if lrec["mode"] == "template" and frec["mode"] != "template":
            steps.append((target_rel, "leave-changed", None))
            continue
        if frec["mode"] == "block":
            if not dst.exists():
                continue
            parts = extract_block(dst.read_bytes(), target_rel)
            if parts is None:
                begin_b, end_b = block_markers_b(target_rel)
                data_now = dst.read_bytes()
                if begin_b not in data_now and end_b not in data_now:
                    continue  # block already removed by hand: nothing to do
                steps.append((target_rel, "leave-changed", None))
                continue
            pre, inner, post = parts
            if sha256_bytes(inner) != lrec.get("payload_sha256"):
                steps.append((target_rel, "leave-changed", None))
                continue
            # the separator newline the kit added is removed only when
            # nothing follows the block (otherwise it is the line break
            # before the user's own appended lines) and the pre-install
            # content really had no trailing newline (per the backup)
            if lrec.get("sep_added") and post == b"" and pre.endswith(b"\n") and frec.get("backup"):
                orig = (target / frec["backup"]).read_bytes()
                if not orig.endswith(b"\n"):
                    pre = pre[:-1]
            steps.append((target_rel, "strip-block", pre + post))
            continue
        if frec.get("backup"):
            check_backup(target, target_rel, frec, stage)
            if dst.exists() and sha256_file(dst) != lrec.get("installed_sha256"):
                steps.append((target_rel, "leave-changed", None))
                continue
            bpath = target / frec["backup"]
            data = (bpath.read_bytes(), stat.S_IMODE(os.lstat(bpath).st_mode) & 0o777)
            steps.append((target_rel, "restore", data))
        else:
            if dst.exists():
                if sha256_file(dst) != lrec.get("installed_sha256"):
                    steps.append((target_rel, "leave-changed", None))
                    continue
                steps.append((target_rel, "delete", None))
    return steps


def cmd_rollback(args):
    target = Path(args.target)
    if not target.exists() or not target.is_dir():
        raise KitError("E_TARGET", "rollback", f"target is not a folder: {target}")
    check_management_dirs(target, "rollback")
    lock, token = acquire_lock(target, "rollback")
    try:
        if journal_path(target).exists():
            raise KitError("E_STATE", "rollback", "an interrupted apply is recorded; run recover first")
        state = load_state(target, "rollback")
        if state is None:
            raise KitError("E_STATE", "rollback", "no install record found")
        steps = plan_rollback(target, state, "rollback")
        notes = []
        for target_rel, how, data in steps:
            dst = target / target_rel
            if how == "restore":
                data, mode = data
                atomic_write_bytes(dst, data)
                dst.chmod(mode)
            elif how == "strip-block":
                keep_mode = stat.S_IMODE(os.lstat(dst).st_mode)
                atomic_write_bytes(dst, data)
                dst.chmod(keep_mode)
            elif how == "delete":
                dst.unlink()
            elif how == "remove-template":
                (state_dir(target) / "templates" / target_rel).unlink()
            elif how == "leave-modified-template":
                notes.append(f"left in place (modified template): {target_rel}")
            elif how == "leave-changed":
                notes.append(f"left in place (changed after install): {target_rel}")
        state_path(target).unlink(missing_ok=True)
    finally:
        release_lock(lock, token)
    print(json.dumps({"rolled_back": True, "notes": notes}, ensure_ascii=False))
    return 0


# ----------------------------------------------------------------- recover
def validate_journal(journal, stage: str):
    if not isinstance(journal, dict) or not isinstance(journal.get("items"), list):
        raise KitError("E_STATE", stage, "journal has unexpected shape")
    for item in journal["items"]:
        if not isinstance(item, dict):
            raise KitError("E_STATE", stage, "journal item is not an object")
        rel = item.get("target")
        if rel not in ALLOWED_TARGETS:
            raise KitError("E_STATE", stage, f"unexpected path in journal: {rel!r}")
        if item.get("action") not in ("copy", "block", "block-update", "template-only"):
            raise KitError("E_STATE", stage, f"bad action in journal: {rel}")
        if item.get("action") == "template-only" and rel not in STANDING_TARGETS:
            raise KitError("E_STATE", stage, f"template-only action for a non-standing target: {rel}")
        if "sep_added" in item and not isinstance(item.get("sep_added"), bool):
            raise KitError("E_STATE", stage, f"bad sep_added in journal: {rel}")
        if not isinstance(item.get("existed_before"), bool):
            raise KitError("E_STATE", stage, f"bad existed_before in journal: {rel}")
        backup = item.get("backup")
        if item["existed_before"] and not backup:
            raise KitError("E_STATE", stage, f"journal item without backup: {rel}")
        if backup is not None:
            validate_record(rel, {"mode": "copy", "existed_before": item["existed_before"],
                                  "backup": backup, "backup_sha256": item.get("backup_sha256")}, stage)
        tb = item.get("template_backup")
        if tb is not None:
            if not isinstance(tb, str) or not tb.startswith(f"{BACKUP_DIR_NAME}/") or ".." in tb.split("/"):
                raise KitError("E_STATE", stage, f"bad template backup path in journal: {rel}")
            if not (isinstance(item.get("template_backup_sha256"), str)
                    and SHA_RE.match(item["template_backup_sha256"])):
                raise KitError("E_STATE", stage, f"template backup without checksum in journal: {rel}")
    return journal


def rollback_from_journal(target: Path, journal: dict, stage: str):
    """Undo an interrupted apply using its journal, with the same checks
    as rollback: files the user changed after the interruption are never
    overwritten; backups are verified before anything is written and
    restored with their original modes."""
    for item in journal["items"]:
        if item.get("backup"):
            check_backup(target, item["target"],
                         {"backup": item["backup"], "backup_sha256": item.get("backup_sha256")}, stage)
        if item.get("template_backup"):
            tb = target / item["template_backup"]
            real = os.path.realpath(tb)
            if not real.startswith(os.path.realpath(target) + os.sep):
                raise KitError("E_STATE", stage, f"template backup escapes target: {item['target']}")
            if not tb.exists() or sha256_file(tb) != item.get("template_backup_sha256"):
                raise KitError("E_STATE", stage, f"template backup missing or changed: {item['target']}")
        assert_no_links_under(target, item["target"], stage)
    restored, left = [], []
    for item in journal["items"]:
        rel = item["target"]
        dst = target / rel
        if item["action"] == "template-only":
            assert_no_links_under(state_dir(target), f"templates/{rel}", stage)
            tdst = state_dir(target) / "templates" / rel
            if item.get("template_backup"):
                data = (target / item["template_backup"]).read_bytes()
                mode = stat.S_IMODE(os.lstat(target / item["template_backup"]).st_mode) & 0o777
                if not tdst.exists() or sha256_file(tdst) != sha256_bytes(data):
                    atomic_write_bytes(tdst, data)
                    tdst.chmod(mode)
                    restored.append(rel)
            elif tdst.exists():
                if sha256_file(tdst) == item.get("payload_sha256"):
                    tdst.unlink()
                    restored.append(rel)
                else:
                    left.append(rel)
            continue
        if item["existed_before"]:
            bpath = target / item["backup"]
            backup_bytes = bpath.read_bytes()
            backup_mode = stat.S_IMODE(os.lstat(bpath).st_mode) & 0o777
            if item["action"] in ("block", "block-update"):
                if not dst.exists():
                    continue
                parts = extract_block(dst.read_bytes(), rel)
                if parts is None:
                    if dst.read_bytes() == backup_bytes:
                        continue
                    left.append(rel)
                    continue
                pre, inner, post = parts
                if sha256_bytes(inner) != item.get("payload_sha256"):
                    left.append(rel)
                    continue
                keep_mode = stat.S_IMODE(os.lstat(dst).st_mode)
                if item["action"] == "block-update":
                    # restore the previous version of the block itself
                    # (from the backup), keeping everything outside it
                    old = extract_block(backup_bytes, rel)
                    if old is not None:
                        atomic_write_bytes(dst, pre + build_block(old[1], rel) + post)
                        dst.chmod(keep_mode)
                        restored.append(rel)
                        continue
                if item.get("sep_added") and post == b"" and pre.endswith(b"\n") \
                        and not backup_bytes.endswith(b"\n"):
                    pre = pre[:-1]
                atomic_write_bytes(dst, pre + post)
                dst.chmod(keep_mode)
                restored.append(rel)
            else:  # copy on an existing file
                if not dst.exists():
                    atomic_write_bytes(dst, backup_bytes)
                    dst.chmod(backup_mode)
                    restored.append(rel)
                elif sha256_file(dst) == item.get("payload_sha256"):
                    atomic_write_bytes(dst, backup_bytes)
                    dst.chmod(backup_mode)
                    restored.append(rel)
                elif sha256_file(dst) == item.get("backup_sha256"):
                    continue
                else:
                    left.append(rel)
        elif dst.exists():
            if sha256_file(dst) == item.get("payload_sha256"):
                dst.unlink()
                restored.append(rel)
            else:
                left.append(rel)
    return restored, left


def cmd_recover(args):
    target = Path(args.target)
    if not target.exists() or not target.is_dir():
        raise KitError("E_TARGET", "recover", f"target is not a folder: {target}")
    report = {"target": str(target)}
    lock, token = None, None
    check_management_dirs(target, "recover")
    try:
        lock, token = acquire_lock(target, "recover")
    except KitError as e:
        if e.code == "E_LOCK" and getattr(args, "force_unlock", False):
            lock_file = state_dir(target) / "lock"
            info = _read_lock(lock_file)
            lock_file.unlink(missing_ok=True)
            report["lock"] = f"force-cleared (was pid {info.get('pid') if info else '?'})"
            lock, token = acquire_lock(target, "recover")
        else:
            raise
    try:
        jp = journal_path(target)
        if jp.exists():
            journal = validate_journal(load_json_strict(jp, "E_STATE", "recover"), "recover")
            state = None
            if state_path(target).exists():
                try:
                    state = load_state(target, "recover")
                except KitError:
                    state = None
            if state is not None and state.get("last_stamp") == journal.get("stamp"):
                jp.unlink(missing_ok=True)
                report["journal"] = "apply had completed; journal cleared"
            else:
                restored, left = rollback_from_journal(target, journal, "recover")
                jp.unlink(missing_ok=True)
                report["journal"] = "rolled back interrupted apply"
                report["restored"] = restored
                if left:
                    report["left_unchanged"] = left
        else:
            report["journal"] = "absent"
        sp = state_path(target)
        if sp.exists():
            try:
                load_state(target, "recover")
                report["state"] = "ok"
            except KitError as e:
                report["state"] = f"invalid: {e.detail}"
        else:
            report["state"] = "absent"
        if "lock" not in report:
            report["lock"] = "held during recover; released at the end"
        backups = target / BACKUP_DIR_NAME
        report["backups"] = sorted(p.name for p in backups.iterdir()) if backups.exists() else []
    finally:
        if lock is not None:
            release_lock(lock, token)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["plan", "apply", "verify", "rollback", "recover"])
    ap.add_argument("--target", required=True)
    ap.add_argument("--force-unlock", action="store_true",
                    help="recover only: clear the lock even if its pid looks alive")
    args = ap.parse_args()
    try:
        fn = {"plan": cmd_plan, "apply": cmd_apply, "verify": cmd_verify,
              "rollback": cmd_rollback, "recover": cmd_recover}[args.command]
        return fn(args)
    except KitError as e:
        print(json.dumps({"error": e.code, "stage": e.stage, "detail": e.detail}, ensure_ascii=False), file=sys.stderr)
        return 3
    except Exception as e:  # never leak a traceback
        print(json.dumps({"error": "E_INTERNAL", "stage": args.command, "detail": str(e)}, ensure_ascii=False), file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
