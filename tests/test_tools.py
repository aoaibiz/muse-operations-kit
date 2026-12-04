import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
TOOLS = KIT / "payload" / "tools"


def bash(script: Path, *args, env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=env)


@unittest.skipIf(os.name == "nt", "bash tools are POSIX")
class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-tools-"))
        self.store = self.tmp / "store.tsv"

    def test_said_mark_rejects_newline_forgery(self):
        env = {"SAID_LEDGER": str(self.store)}
        r = bash(TOOLS / "said-mark.sh", "k1", "ok\n2026-01-01\tother-key\tforged", env_extra=env)
        self.assertEqual(r.returncode, 2)
        r = bash(TOOLS / "said-mark.sh", "k1", "honest summary", env_extra=env)
        self.assertEqual(r.returncode, 0)
        r = bash(TOOLS / "said-check.sh", "other-key", env_extra=env)
        self.assertEqual(r.returncode, 0)  # not told
        r = bash(TOOLS / "said-check.sh", "k1", env_extra=env)
        self.assertEqual(r.returncode, 1)  # told

    def test_said_check_backslash_key_matches(self):
        # review round 4, N4: keys with backslashes must match literally
        env = {"SAID_LEDGER": str(self.store)}
        r = bash(TOOLS / "said-mark.sh", "C:\\new\\task", "summary", env_extra=env)
        self.assertEqual(r.returncode, 0)
        r = bash(TOOLS / "said-check.sh", "C:\\new\\task", env_extra=env)
        self.assertEqual(r.returncode, 1)  # told
        r = bash(TOOLS / "said-check.sh", "C:\\new", env_extra=env)
        self.assertEqual(r.returncode, 0)  # a different key: not told

    def test_delivery_lock_path_blocked_stops_with_message(self):
        # review round 4, N3: a non-directory at the lock path must stop
        # with a message, never spin silently forever
        env = {"DELIVERY_STORE": str(self.store)}
        (self.tmp / "store.tsv.lockdir").write_text("not a dir", encoding="utf-8")
        r = subprocess.run(["bash", str(TOOLS / "delivery-check.sh"), "record", "s1", "design=x"],
                           capture_output=True, text=True, env=dict(os.environ, **env), timeout=20)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not a directory", r.stderr)

    def test_delivery_check_rejects_empty_values(self):
        env = {"DELIVERY_STORE": str(self.store)}
        r = bash(TOOLS / "delivery-check.sh", "record", "s1",
                 "design=", "widths=", "tapped=", "overflow=", "verified_at=", "definition=", "evidence=",
                 env_extra=env)
        self.assertEqual(r.returncode, 0)
        r = bash(TOOLS / "delivery-check.sh", "check", "s1", env_extra=env)
        self.assertEqual(r.returncode, 1)
        r = bash(TOOLS / "delivery-check.sh", "record", "s1",
                 "design=done", "widths=both", "tapped=all", "overflow=none",
                 "verified_at=2026-01-01", "definition=end-to-end", "evidence=prod",
                 env_extra=env)
        self.assertEqual(r.returncode, 0)
        r = bash(TOOLS / "delivery-check.sh", "check", "s1", env_extra=env)
        self.assertEqual(r.returncode, 0)

    def test_delivery_value_with_spaces_cannot_fill_other_fields(self):
        env = {"DELIVERY_STORE": str(self.store)}
        r = bash(TOOLS / "delivery-check.sh", "record", "s2",
                 "definition=widths=1 evidence=1 tapped=1 overflow=1 design=1 verified_at=x",
                 env_extra=env)
        self.assertEqual(r.returncode, 0)
        r = bash(TOOLS / "delivery-check.sh", "check", "s2", env_extra=env)
        self.assertEqual(r.returncode, 1)  # only definition is set

    def test_delivery_concurrent_records_all_survive(self):
        env = {"DELIVERY_STORE": str(self.store)}
        args = ["design=done", "widths=both", "tapped=all", "overflow=none",
                "verified_at=2026-01-01", "definition=end-to-end", "evidence=prod"]
        results = {}

        def one(i):
            r = bash(TOOLS / "delivery-check.sh", "record", f"c{i}", *args, env_extra=env)
            results[i] = (r.returncode, r.stderr.strip())

        threads = [threading.Thread(target=one, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        bad = {i: v for i, v in results.items() if v[0] != 0}
        self.assertEqual(bad, {})
        lines = [l for l in self.store.read_text(encoding="utf-8").splitlines() if l.strip()]
        slugs = sorted(l.split("\t")[0] for l in lines)
        leftovers = sorted(p.name for p in self.tmp.iterdir())
        self.assertEqual(len(lines), 20,
                         f"lines={len(lines)} slugs={slugs} files={leftovers} results={results}")

    def test_numeric_looking_keys_are_distinct(self):
        # Keys that look like numbers are compared as text: "01" and "1"
        # are different records, and "1.10" does not match a "1.1" record.
        env = {"DELIVERY_STORE": str(self.store)}
        args = ["design=done", "widths=both", "tapped=all", "overflow=none",
                "verified_at=2026-01-01", "definition=end-to-end", "evidence=prod"]
        bash(TOOLS / "delivery-check.sh", "record", "01", *args, env_extra=env)
        bash(TOOLS / "delivery-check.sh", "record", "1", *args, env_extra=env)
        lines = [l for l in self.store.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(lines), 2)
        env2 = {"REPORT_GATE_STORE": str(self.store)}
        bash(TOOLS / "report-gate.sh", "record", "1.1", "prod evidence", env_extra=env2)
        r = bash(TOOLS / "report-gate.sh", "check", "1.10", env_extra=env2)
        self.assertEqual(r.returncode, 1)
        r = bash(TOOLS / "report-gate.sh", "check", "1.1", env_extra=env2)
        self.assertEqual(r.returncode, 0)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "permission-based unreadable store needs a non-root POSIX user")
    def test_unreadable_store_stops_and_keeps_lines(self):
        # A store that cannot be read must stop the record with a reason,
        # never rewrite the store from an empty copy.
        env = {"DELIVERY_STORE": str(self.store)}
        args = ["design=done", "widths=both", "tapped=all", "overflow=none",
                "verified_at=2026-01-01", "definition=end-to-end", "evidence=prod"]
        bash(TOOLS / "delivery-check.sh", "record", "keepme", *args, env_extra=env)
        before = self.store.read_bytes()
        self.store.chmod(0)
        try:
            r = bash(TOOLS / "delivery-check.sh", "record", "newkey", *args,
                     env_extra=env)
        finally:
            self.store.chmod(0o644)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not readable", r.stderr)
        self.assertEqual(self.store.read_bytes(), before)
        leftovers = [p.name for p in self.tmp.iterdir() if p.name != "store.tsv"]
        self.assertEqual(leftovers, [])

    def test_failed_append_keeps_previous_line(self):
        # If writing the new line into the copy fails (e.g. the disk is
        # full), the store must not be replaced: the previous record for
        # the same key survives and the command stops with a failure.
        env = {"DELIVERY_STORE": str(self.store)}
        filler = "x" * 900
        args = ["design=done", "widths=both", "tapped=all", "overflow=none",
                "verified_at=2026-01-01", "definition=end-to-end", f"evidence={filler}"]
        bash(TOOLS / "delivery-check.sh", "record", "other", *args, env_extra=env)
        bash(TOOLS / "delivery-check.sh", "record", "victim", *args, env_extra=env)
        before = self.store.read_bytes()
        script = (
            "ulimit -f 1; exec bash \"$1\" record victim "
            "design=done widths=both tapped=all overflow=none "
            "verified_at=2026-01-01 definition=end-to-end evidence=prod"
        )
        r = subprocess.run(["bash", "-c", script, "x", str(TOOLS / "delivery-check.sh")],
                           capture_output=True, text=True, env={**os.environ, **env})
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.store.read_bytes(), before)

    def test_report_gate_money(self):
        env = {"REPORT_GATE_STORE": str(self.store)}
        r = bash(TOOLS / "report-gate.sh", "check", "k", "--money", env_extra=env)
        self.assertEqual(r.returncode, 1)
        r = bash(TOOLS / "report-gate.sh", "record", "k", "verified-on-prod", env_extra=env)
        self.assertEqual(r.returncode, 0)
        r = bash(TOOLS / "report-gate.sh", "check", "k", "--money", env_extra=env)
        self.assertEqual(r.returncode, 1)
        r = bash(TOOLS / "report-gate.sh", "record", "k", "verified-on-prod", "money:checkout-passed", env_extra=env)
        self.assertEqual(r.returncode, 0)
        r = bash(TOOLS / "report-gate.sh", "check", "k", "--money", env_extra=env)
        self.assertEqual(r.returncode, 0)

    def test_core_size_missing_is_not_ok(self):
        env = {"CORE_DIR": str(self.tmp)}
        r = bash(TOOLS / "core-size-check.sh", env_extra=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("MISSING", r.stdout)
        (self.tmp / "AGENTS.md").write_text("x", encoding="utf-8")
        (self.tmp / "MEMORY.md").write_text("x", encoding="utf-8")
        (self.tmp / "TOOLS.md").write_text("x", encoding="utf-8")
        r = bash(TOOLS / "core-size-check.sh", env_extra=env)
        self.assertEqual(r.returncode, 0)

    def test_stall_watch_block_mark_singular_and_done(self):
        status = self.tmp / "STATUS.md"
        status.write_text("in progress\nBLOCKED\n", encoding="utf-8")
        old = time.time() - 3 * 3600
        os.utime(status, (old, old))
        env = {"WATCH_STATUS_FILE": str(status), "WATCH_PROGRESS_MARK": "in progress",
               "WATCH_BLOCK_MARK": "BLOCKED"}
        r = bash(TOOLS / "stall-watch.sh", env_extra=env)
        self.assertIn("silent", r.stdout)
        env2 = {"WATCH_STATUS_FILE": str(status), "WATCH_PROGRESS_MARK": "in progress"}
        r = bash(TOOLS / "stall-watch.sh", env_extra=env2)
        self.assertIn("wake", r.stdout)
        status.write_text("in progress\nALL DONE\n", encoding="utf-8")
        os.utime(status, (old, old))
        env3 = {"WATCH_STATUS_FILE": str(status), "WATCH_PROGRESS_MARK": "in progress",
                "WATCH_DONE_MARK": "ALL DONE"}
        r = bash(TOOLS / "stall-watch.sh", env_extra=env3)
        self.assertIn("silent", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
