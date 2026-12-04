import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
CHECK = KIT / "scripts" / "check_release.py"
MAKE_MANIFEST = KIT / "scripts" / "make_manifest.py"

FAKES = {
    "sk-ant": "sk-ant-" + "api03-" + "A" * 30,
    "sk-proj": "sk-proj-" + "B" * 30,
    "github_pat": "github" + "_pat_" + "C" * 30,
    "gho": "gh" + "o_" + "D" * 30,
    "google-api": "AI" + "za" + "E" * 35,
    "stripe-live": "sk" + "_live_" + "F" * 24,
    "jwt": "eyJ" + "G" * 12 + ".eyJ" + "H" * 12 + "." + "I" * 16,
    "encrypted-key": "-----BEGIN ENCRYPTED " + "PRIVATE KEY-----",
    "pgp-key": "-----BEGIN PGP " + "PRIVATE KEY BLOCK-----",
    "password-assign": "pass" + 'word = "sup3r' + 'secretvalue"',
    "phone": "090" + "-1234" + "-5678",
    "long-id": "12345678" + "9012345678",
    "home-no-slash": "see `/ho" + "me/alice` for details",
    "win-path": "C:" + "\\Users" + "\\alice\\secret.txt",
    "root-path": "stored under /ro" + "ot/keys",
    "ts-host": "box.tail1234" + ".ts" + ".net",
}


class CheckReleaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-check-"))
        self.kit = self.tmp / "kit"
        shutil.copytree(KIT, self.kit, ignore=shutil.ignore_patterns(".git", "__pycache__"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def regen_and_check(self):
        subprocess.run([sys.executable, str(self.kit / "scripts" / "make_manifest.py")],
                       capture_output=True, text=True, check=True)
        return subprocess.run([sys.executable, str(self.kit / "scripts" / "check_release.py"), str(self.kit)],
                              capture_output=True, text=True)

    def test_clean_kit_passes(self):
        r = self.regen_and_check()
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_planted_fakes_are_caught(self):
        for name, fake in FAKES.items():
            with self.subTest(kind=name):
                doc = self.kit / "docs" / f"planted-{name}.md"
                doc.write_text(f"leak: {fake}\n", encoding="utf-8")
                r = self.regen_and_check()
                self.assertEqual(r.returncode, 1, f"{name} was not caught:\n{r.stdout}")
                self.assertIn(f"planted-{name}.md", r.stdout)
                doc.unlink()

    def test_pyc_artifact_is_a_finding(self):
        pyc_dir = self.kit / "tests" / "__pycache__"
        pyc_dir.mkdir(exist_ok=True)
        (pyc_dir / "x.cpython-312.pyc").write_bytes(b"\x00\x01")
        r = self.regen_and_check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("build artifact", r.stdout)

    def test_symlink_is_a_finding(self):
        outside = self.tmp / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        (self.kit / "docs" / "evil-link.md").symlink_to(outside)
        r = self.regen_and_check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("symlink", r.stdout)

    def test_recompile_word_does_not_exempt_other_files(self):
        doc = self.kit / "docs" / "planted-recompile.md"
        fake = "gh" + "p_" + "A" * 30
        doc.write_text(f"see re.compile(r'x') and also {fake}\n", encoding="utf-8")
        r = self.regen_and_check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("planted-recompile.md", r.stdout)
        doc.unlink()

    def test_denylist_missing_file_is_a_finding_not_traceback(self):
        env = dict(os.environ, MUSE_KIT_DENYLIST=str(self.tmp / "no-such-list.txt"))
        subprocess.run([sys.executable, str(self.kit / "scripts" / "make_manifest.py")],
                       capture_output=True, text=True, check=True)
        r = subprocess.run([sys.executable, str(self.kit / "scripts" / "check_release.py"), str(self.kit)],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("denylist file not found", r.stdout)
        self.assertNotIn("Traceback", r.stdout + r.stderr)

    def test_denylist_variants_caught(self):
        deny = self.tmp / "deny.txt"
        deny.write_text("Acme Holdings KK\n", encoding="utf-8")
        env = dict(os.environ, MUSE_KIT_DENYLIST=str(deny))
        doc = self.kit / "docs" / "planted-variant.md"
        doc.write_text("by ACME  HOLDINGS (lowercase and spacing variant)\n", encoding="utf-8")
        subprocess.run([sys.executable, str(self.kit / "scripts" / "make_manifest.py")],
                       capture_output=True, text=True, check=True)
        r = subprocess.run([sys.executable, str(self.kit / "scripts" / "check_release.py"), str(self.kit)],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("denylist literal", r.stdout)
        doc.unlink()

    def test_denylist_status_is_reported(self):
        r = self.regen_and_check()
        self.assertIn("denylist: not used", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
