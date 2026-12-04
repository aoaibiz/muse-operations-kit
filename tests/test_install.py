import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
INSTALL = KIT / "scripts" / "install.py"
ON_WINDOWS = os.name == "nt"


def run(*args, expect=0, install=INSTALL):
    r = subprocess.run([sys.executable, str(install), *args], capture_output=True, text=True)
    if expect is not None and r.returncode != expect:
        raise AssertionError(f"cmd {args} exit {r.returncode} != {expect}\nstdout={r.stdout}\nstderr={r.stderr}")
    return r


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-test-"))
        self.home = self.tmp / "home"
        self.home.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_fresh_install_and_verify(self):
        run("plan", "--target", str(self.home))
        run("apply", "--target", str(self.home))
        r = run("verify", "--target", str(self.home))
        self.assertEqual(json.loads(r.stdout)["problems"], 0)
        self.assertEqual((self.home / "AGENTS.md").read_bytes(), (KIT / "payload" / "AGENTS.md").read_bytes())

    def test_idempotent(self):
        run("apply", "--target", str(self.home))
        first = (self.home / "AGENTS.md").read_bytes()
        run("apply", "--target", str(self.home))
        self.assertEqual((self.home / "AGENTS.md").read_bytes(), first)
        run("verify", "--target", str(self.home))

    def test_reinstall_then_rollback_returns_to_pre_kit(self):
        run("apply", "--target", str(self.home))
        run("apply", "--target", str(self.home))
        run("rollback", "--target", str(self.home))
        self.assertFalse((self.home / "AGENTS.md").exists())
        self.assertFalse((self.home / "tools" / "said-check.sh").exists())

    def test_existing_file_template_only_and_rollback_exact(self):
        original = "# My own rules\nkeep me exactly\n"
        (self.home / "AGENTS.md").write_text(original, encoding="utf-8")
        (self.home / "AGENTS.md").chmod(0o600)
        run("apply", "--target", str(self.home))
        # standing files are never appended to: the user's file is untouched,
        # the template waits under the management folder
        self.assertEqual((self.home / "AGENTS.md").read_text(encoding="utf-8"), original)
        self.assertTrue((self.home / ".muse-ops-kit" / "templates" / "AGENTS.md").exists())
        run("verify", "--target", str(self.home))
        run("rollback", "--target", str(self.home))
        self.assertEqual((self.home / "AGENTS.md").read_text(encoding="utf-8"), original)
        if not ON_WINDOWS:  # Windows stat has no POSIX mode bits
            self.assertEqual((self.home / "AGENTS.md").stat().st_mode & 0o777, 0o600)

    def test_doc_file_block_append_and_rollback(self):
        docs = self.home / "memory"
        docs.mkdir(parents=True)
        original = "# my open items\n"
        (docs / "open-items.md").write_text(original, encoding="utf-8")
        run("apply", "--target", str(self.home))
        text = (docs / "open-items.md").read_text(encoding="utf-8")
        self.assertIn("muse-operations-kit:begin memory/open-items.md", text)
        run("rollback", "--target", str(self.home))
        self.assertEqual((docs / "open-items.md").read_text(encoding="utf-8"), original)

    def test_double_apply_same_second_keeps_original_backup(self):
        original = "# mine\n"
        (self.home / "AGENTS.md").write_text(original, encoding="utf-8")
        run("apply", "--target", str(self.home))
        run("apply", "--target", str(self.home))
        run("rollback", "--target", str(self.home))
        self.assertEqual((self.home / "AGENTS.md").read_text(encoding="utf-8"), original)

    def test_user_edit_of_standing_file_not_duplicated(self):
        run("apply", "--target", str(self.home))
        p = self.home / "AGENTS.md"
        p.write_text(p.read_text(encoding="utf-8").replace("柱（絶対に守る決まり", "柱（書き換えた"), encoding="utf-8")
        edited = p.read_bytes()
        run("apply", "--target", str(self.home))
        # the edited file became the user's own: kit must not append a second copy
        self.assertEqual(p.read_bytes(), edited)

    def test_existing_shell_script_conflict(self):
        tools = self.home / "tools"
        tools.mkdir()
        mine = "#!/usr/bin/env bash\necho mine\n"
        (tools / "said-check.sh").write_text(mine, encoding="utf-8")
        r = run("apply", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_CONFLICT")
        self.assertEqual((tools / "said-check.sh").read_text(encoding="utf-8"), mine)

    def test_rollback_leaves_edited_files(self):
        # files the user changed after install are left in place and
        # reported; everything else is rolled back (review round 3, Q2)
        run("apply", "--target", str(self.home))
        (self.home / "MEMORY.md").write_text("user edit after install", encoding="utf-8")
        r = run("rollback", "--target", str(self.home))
        out = json.loads(r.stdout)
        self.assertEqual((self.home / "MEMORY.md").read_text(encoding="utf-8"), "user edit after install")
        self.assertTrue(any("MEMORY.md" in n for n in out["notes"]))
        self.assertFalse((self.home / "AGENTS.md").exists())
        self.assertNotIn("Traceback", r.stderr)

    def test_tampered_payload_fails_checksum(self):
        kit_copy = self.tmp / "kit"
        shutil.copytree(KIT, kit_copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        tp = kit_copy / "payload" / "TOOLS.md"
        tp.write_text(tp.read_text(encoding="utf-8") + "\ntampered\n", encoding="utf-8")
        r = subprocess.run([sys.executable, str(kit_copy / "scripts" / "install.py"), "plan", "--target", str(self.home)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_CHECKSUM")

    def test_tampered_state_cannot_escape(self):
        run("apply", "--target", str(self.home))
        outside = self.tmp / "outside"
        outside.mkdir()
        victim = outside / "victim.txt"
        victim.write_text("precious", encoding="utf-8")
        sp = self.home / ".muse-ops-kit" / "state.json"
        state = json.loads(sp.read_text(encoding="utf-8"))
        state["files"][str(victim)] = {"mode": "zz", "existed_before": False}
        sp.write_text(json.dumps(state), encoding="utf-8")
        r = run("rollback", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_STATE")
        self.assertEqual(victim.read_text(encoding="utf-8"), "precious")

    def test_tampered_state_setuid_mode_rejected(self):
        run("apply", "--target", str(self.home))
        sp = self.home / ".muse-ops-kit" / "state.json"
        state = json.loads(sp.read_text(encoding="utf-8"))
        state["files"]["AGENTS.md"]["orig_mode"] = "0o4777"
        sp.write_text(json.dumps(state), encoding="utf-8")
        r = run("rollback", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_STATE")

    @unittest.skipIf(ON_WINDOWS, "symlink creation differs on Windows")
    def test_symlink_target_refused(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        victim = outside / "victim.md"
        victim.write_text("outside", encoding="utf-8")
        (self.home / "AGENTS.md").symlink_to(victim)
        r = run("apply", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(victim.read_text(encoding="utf-8"), "outside")

    def test_stale_lock_with_dead_pid_is_cleared(self):
        run("apply", "--target", str(self.home))
        lock = self.home / ".muse-ops-kit" / "lock"
        lock.write_text(json.dumps({"pid": 99999999, "time": 1, "token": "x"}), encoding="utf-8")
        run("apply", "--target", str(self.home))

    def test_live_lock_blocks_and_force_unlock_recovers(self):
        run("apply", "--target", str(self.home))
        lock = self.home / ".muse-ops-kit" / "lock"
        lock.write_text(json.dumps({"pid": os.getpid(), "time": 1, "token": "x"}), encoding="utf-8")
        r = run("recover", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_LOCK")
        r = run("recover", "--target", str(self.home), "--force-unlock")
        self.assertIn("force-cleared", json.loads(r.stdout)["lock"])
        self.assertFalse(lock.exists())

    def test_interrupted_apply_recovered_by_journal(self):
        # simulate an apply that atomically wrote the block, then died:
        # journal + backup exist, state does not. A line the user added
        # after the interruption (outside the block) must survive recover.
        import hashlib
        sd = self.home / ".muse-ops-kit"
        sd.mkdir(parents=True)
        backup_root = self.home / ".muse-ops-kit-backup" / "stamp-test"
        (backup_root / "memory").mkdir(parents=True)
        original = "# original open items\n"
        (backup_root / "memory" / "open-items.md").write_bytes(original.encode())
        (self.home / "memory").mkdir(parents=True)
        payload = (KIT / "payload" / "memory" / "open-items.md").read_bytes()
        begin = b"<!-- muse-operations-kit:begin memory/open-items.md -->"
        end = b"<!-- muse-operations-kit:end memory/open-items.md -->"
        written = original.encode() + begin + b"\n" + payload + end + b"\n" + b"- user line after crash\n"
        (self.home / "memory" / "open-items.md").write_bytes(written)
        journal = {"stamp": "stamp-test", "backup": ".muse-ops-kit-backup/stamp-test",
                   "items": [{"target": "memory/open-items.md", "action": "block",
                              "existed_before": True,
                              "backup": ".muse-ops-kit-backup/stamp-test/memory/open-items.md",
                              "backup_sha256": hashlib.sha256(original.encode()).hexdigest(),
                              "payload_sha256": hashlib.sha256(payload).hexdigest()}]}
        (sd / "journal.json").write_text(json.dumps(journal), encoding="utf-8")
        r = run("recover", "--target", str(self.home))
        out = json.loads(r.stdout)
        self.assertEqual(out["journal"], "rolled back interrupted apply")
        after = (self.home / "memory" / "open-items.md").read_bytes()
        self.assertIn(b"- user line after crash", after)
        self.assertIn(b"# original open items", after)
        self.assertNotIn(b"muse-operations-kit:begin", after)

    def test_recover_reports(self):
        run("apply", "--target", str(self.home))
        r = run("recover", "--target", str(self.home))
        out = json.loads(r.stdout)
        self.assertEqual(out["state"], "ok")
        self.assertTrue(len(out["backups"]) >= 1)

    @unittest.skipIf(ON_WINDOWS, "executable bit differs on Windows")
    def test_shell_tools_installed_executable(self):
        run("apply", "--target", str(self.home))
        tool = self.home / "tools" / "said-check.sh"
        self.assertTrue(tool.exists())
        self.assertTrue(tool.stat().st_mode & 0o111)

    # --- review round 2: user edits after install must survive rollback ---
    def test_rollback_never_touches_template_only_file(self):
        (self.home / "AGENTS.md").write_text("# My own rules\n", encoding="utf-8")
        run("apply", "--target", str(self.home))
        (self.home / "AGENTS.md").write_text("# migrated core (user's own)\n", encoding="utf-8")
        run("rollback", "--target", str(self.home))
        self.assertEqual((self.home / "AGENTS.md").read_text(encoding="utf-8"),
                         "# migrated core (user's own)\n")
        self.assertFalse((self.home / ".muse-ops-kit" / "templates" / "AGENTS.md").exists())

    def test_rollback_preserves_lines_added_outside_block(self):
        target = self.home / "memory" / "open-items.md"
        target.parent.mkdir(parents=True)
        target.write_text("# mine\n- item 1\n", encoding="utf-8")
        run("apply", "--target", str(self.home))
        with open(target, "a", encoding="utf-8") as f:
            f.write("- NEW item added after install\n")
        run("rollback", "--target", str(self.home))
        text = target.read_text(encoding="utf-8")
        self.assertIn("- NEW item added after install", text)
        self.assertIn("- item 1", text)
        self.assertNotIn("muse-operations-kit:begin", text)

    def test_edit_then_reapply_then_rollback_leaves_file(self):
        run("apply", "--target", str(self.home))
        (self.home / "AGENTS.md").write_text("# user's own pillars now\n", encoding="utf-8")
        run("apply", "--target", str(self.home))  # modified -> skipped, not an error
        r = run("rollback", "--target", str(self.home))
        out = json.loads(r.stdout)
        self.assertEqual((self.home / "AGENTS.md").read_text(encoding="utf-8"),
                         "# user's own pillars now\n")
        self.assertTrue(any("AGENTS.md" in n for n in out["notes"]))

    def test_modified_files_skipped_on_update(self):
        run("apply", "--target", str(self.home))
        ledger = self.home / "memory" / "open-items.md"
        with open(ledger, "a", encoding="utf-8") as f:
            f.write("- my real open item\n")
        tool = self.home / "tools" / "said-check.sh"
        with open(tool, "a", encoding="utf-8") as f:
            f.write("# user tweak\n")
        plan = json.loads(run("plan", "--target", str(self.home)).stdout)["plan"]
        actions = {i["target"]: i["action"] for i in plan}
        self.assertEqual(actions["memory/open-items.md"], "modified")
        self.assertEqual(actions["tools/said-check.sh"], "modified")
        out = json.loads(run("apply", "--target", str(self.home)).stdout)
        self.assertIn("memory/open-items.md", out["skipped_modified"])
        self.assertIn("- my real open item", ledger.read_text(encoding="utf-8"))
        self.assertIn("# user tweak", tool.read_text(encoding="utf-8"))

    def test_apply_refuses_when_journal_left(self):
        run("apply", "--target", str(self.home))
        (self.home / ".muse-ops-kit" / "journal.json").write_text("{}", encoding="utf-8")
        r = run("apply", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_STATE")

    def test_crash_mid_apply_auto_rolls_back(self):
        # an exception mid-apply rolls the partial apply back on the spot
        # (review round 3, Q1/Q6): no half-written state, no journal left
        sys.path.insert(0, str(KIT / "scripts"))
        import install as inst
        calls = {"n": 0}
        orig = inst.apply_write

        def flaky(*a, **kw):
            calls["n"] += 1
            if calls["n"] == 3:
                raise RuntimeError("simulated crash")
            return orig(*a, **kw)

        inst.apply_write = flaky
        try:
            import argparse
            with self.assertRaises(RuntimeError):
                inst.cmd_apply(argparse.Namespace(target=str(self.home)))
        finally:
            inst.apply_write = orig
        self.assertFalse((self.home / ".muse-ops-kit" / "journal.json").exists())
        self.assertFalse((self.home / "AGENTS.md").exists())
        self.assertFalse((self.home / "MEMORY.md").exists())
        self.assertFalse((self.home / ".muse-ops-kit" / "state.json").exists())

    @unittest.skipIf(ON_WINDOWS, "executable bit differs on Windows")
    def test_recover_restores_executable_bit(self):
        # review round 3, Q3: recover must restore the backup's mode, or
        # the installed tools silently stop being executable
        import hashlib
        run("apply", "--target", str(self.home))
        tool = self.home / "tools" / "said-check.sh"
        v1 = tool.read_bytes()
        tool.write_bytes(b"#!/usr/bin/env bash\necho v2-in-progress\n")
        tool.chmod(0o600)
        sd = self.home / ".muse-ops-kit"
        backup_root = self.home / ".muse-ops-kit-backup" / "stamp-crash"
        (backup_root / "tools").mkdir(parents=True)
        bp = backup_root / "tools" / "said-check.sh"
        bp.write_bytes(v1)
        bp.chmod(0o755)
        journal = {"stamp": "stamp-crash", "backup": ".muse-ops-kit-backup/stamp-crash",
                   "items": [{"target": "tools/said-check.sh", "action": "copy",
                              "existed_before": True,
                              "backup": ".muse-ops-kit-backup/stamp-crash/tools/said-check.sh",
                              "backup_sha256": hashlib.sha256(v1).hexdigest(),
                              "payload_sha256": hashlib.sha256(b"#!/usr/bin/env bash\necho v2-in-progress\n").hexdigest()}]}
        (sd / "journal.json").write_text(json.dumps(journal), encoding="utf-8")
        run("recover", "--target", str(self.home))
        self.assertEqual(tool.read_bytes(), v1)
        self.assertTrue(tool.stat().st_mode & 0o111, "tool lost its executable bit")

    def test_block_file_bytes_preserved_exactly(self):
        # review round 3: block surgery is byte-based — CRLF, non-UTF-8
        # bytes and a missing trailing newline outside the block survive
        target = self.home / "memory" / "open-items.md"
        target.parent.mkdir(parents=True)
        original = b"# head\r\nline with \xff\xfe bytes\r\nno trailing newline"
        target.write_bytes(original)
        run("apply", "--target", str(self.home))
        run("rollback", "--target", str(self.home))
        self.assertEqual(target.read_bytes(), original)

    def test_rollback_refused_while_journal_present(self):
        run("apply", "--target", str(self.home))
        (self.home / ".muse-ops-kit" / "journal.json").write_text("{}", encoding="utf-8")
        r = run("rollback", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_STATE")

    def test_template_record_for_doc_target_rejected(self):
        # review round 4, N1: template records are only for standing files
        run("apply", "--target", str(self.home))
        sp = self.home / ".muse-ops-kit" / "state.json"
        state = json.loads(sp.read_text(encoding="utf-8"))
        state["files"]["memory/open-items.md"] = {
            "mode": "template", "existed_before": False,
            "payload_sha256": "0" * 64}
        sp.write_text(json.dumps(state), encoding="utf-8")
        r = run("rollback", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_STATE")

    @unittest.skipIf(ON_WINDOWS, "symlink creation differs on Windows")
    def test_templates_copy_symlink_refused_on_rollback(self):
        # review round 4, N1: a symlink in place of the template copy must
        # stop rollback before anything is unlinked through it
        (self.home / "AGENTS.md").write_text("# user's own\n", encoding="utf-8")
        run("apply", "--target", str(self.home))
        outside = self.tmp / "victim.md"
        payload = (KIT / "payload" / "AGENTS.md").read_bytes()
        outside.write_bytes(payload)
        tdst = self.home / ".muse-ops-kit" / "templates" / "AGENTS.md"
        tdst.unlink()
        tdst.symlink_to(outside)
        r = run("rollback", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(outside.read_bytes(), payload)

    def test_recover_restores_previous_block_on_update(self):
        # review round 4, N2: an interrupted block-update must put the
        # previous block back, not strip the block entirely
        import hashlib
        ledger = self.home / "memory" / "open-items.md"
        ledger.parent.mkdir(parents=True)
        ledger.write_text("# mine\n", encoding="utf-8")
        run("apply", "--target", str(self.home))
        target = self.home / "memory" / "open-items.md"
        v1_bytes = target.read_bytes()
        begin = b"<!-- muse-operations-kit:begin memory/open-items.md -->"
        end = b"<!-- muse-operations-kit:end memory/open-items.md -->"
        pre, rest = v1_bytes.split(begin, 1)
        _inner, post = rest.split(end, 1)
        v2_inner = b"FAKE V2 BLOCK\n"
        target.write_bytes(pre + begin + b"\n" + v2_inner + end + post)
        sd = self.home / ".muse-ops-kit"
        backup_root = self.home / ".muse-ops-kit-backup" / "stamp-upd"
        (backup_root / "memory").mkdir(parents=True)
        (backup_root / "memory" / "open-items.md").write_bytes(v1_bytes)
        journal = {"stamp": "stamp-upd", "backup": ".muse-ops-kit-backup/stamp-upd",
                   "items": [{"target": "memory/open-items.md", "action": "block-update",
                              "existed_before": True,
                              "backup": ".muse-ops-kit-backup/stamp-upd/memory/open-items.md",
                              "backup_sha256": hashlib.sha256(v1_bytes).hexdigest(),
                              "payload_sha256": hashlib.sha256(v2_inner).hexdigest()}]}
        (sd / "journal.json").write_text(json.dumps(journal), encoding="utf-8")
        run("recover", "--target", str(self.home))
        self.assertEqual(target.read_bytes(), v1_bytes)
        run("verify", "--target", str(self.home))

    def test_history_tamper_rejected(self):
        (self.home / "AGENTS.md").write_text("# orig\n", encoding="utf-8")
        run("apply", "--target", str(self.home))
        sp = self.home / ".muse-ops-kit" / "state.json"
        state = json.loads(sp.read_text(encoding="utf-8"))
        state["history"][-1]["records"]["/etc/passwd"] = {
            "mode": "copy", "existed_before": False, "installed_sha256": "0" * 64}
        sp.write_text(json.dumps(state), encoding="utf-8")
        r = run("rollback", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_STATE")
        self.assertEqual((self.home / "AGENTS.md").read_text(encoding="utf-8"), "# orig\n")

    def test_backup_tamper_detected_before_any_write(self):
        # a file already identical to the payload is installed as "copy"
        # with a backup of the pre-existing content
        scene = self.home / "memory" / "scenes" / "work-rules.md"
        scene.parent.mkdir(parents=True)
        payload = (KIT / "payload" / "memory" / "scenes" / "work-rules.md").read_bytes()
        scene.write_bytes(payload)
        (self.home / "AGENTS.md").write_text("# orig agents\n", encoding="utf-8")
        run("apply", "--target", str(self.home))
        backups = list((self.home / ".muse-ops-kit-backup").rglob("work-rules.md"))
        self.assertEqual(len(backups), 1)
        backups[0].write_text("# tampered backup\n", encoding="utf-8")
        r = run("rollback", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_STATE")
        # nothing was written: state and files are exactly as before
        self.assertTrue((self.home / ".muse-ops-kit" / "state.json").exists())
        self.assertEqual(scene.read_bytes(), payload)
        self.assertEqual((self.home / "AGENTS.md").read_text(encoding="utf-8"), "# orig agents\n")

    @unittest.skipIf(ON_WINDOWS, "symlink creation differs on Windows")
    def test_templates_dir_symlink_refused(self):
        (self.home / "AGENTS.md").write_text("# mine\n", encoding="utf-8")
        sd = self.home / ".muse-ops-kit"
        sd.mkdir(parents=True)
        outside = self.tmp / "outside"
        outside.mkdir()
        (sd / "templates").symlink_to(outside, target_is_directory=True)
        r = run("apply", "--target", str(self.home), expect=None)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stderr)["error"], "E_TARGET")
        self.assertFalse((outside / "AGENTS.md").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
