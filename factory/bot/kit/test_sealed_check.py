"""The stand-in cargo must still be found, and must still refuse, when the check is shut in."""
import hashlib
import tempfile
import unittest
from pathlib import Path

import sealed_check
from test_wall import gate

RULE = """
METADATA = ["metadata"]
def reject_workspace_config(work): pass
def piece_command(argv, work): return False
def acceptance_target(argv, work):
    if argv[:2] != ["test", "--locked"]: raise ValueError("outside the contract")
    return work / "target"
"""


class SealedCheckTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name).resolve() / "tree"
        self.tree.mkdir()
        self.rule = self.tree.parent / "rule.py"
        self.rule.write_text(RULE)

    def faults(self, code):
        (self.tree / "x.py").write_text(code)
        return sealed_check.faults(gate, self.tree, {"done": "python3 x.py", "files": ["a/lib.rs"]}, self.rule)

    def test_a_refused_call_is_named_and_an_allowed_one_is_not(self):
        call = "import subprocess; subprocess.run(['cargo', 'test', {!r}])"
        self.assertIn("outside the contract", "".join(self.faults(call.format("--release"))))
        self.assertEqual(self.faults(call.format("--locked")), [])
        self.assertTrue((self.tree / "target").is_dir())  # the stand-in really ran

    def test_a_build_setting_the_tester_refuses_is_named(self):
        call = "import os, subprocess; subprocess.run(['cargo', 'test', '--locked'], env=dict(os.environ, {}='never'))"
        self.assertIn("CARGO_TERM_COLOR", "".join(self.faults(call.format("CARGO_TERM_COLOR"))))
        self.assertEqual(self.faults(call.format("PLAIN_NAME")), [])

    def test_the_first_piece_form_is_refused_once_it_is_bound_to_another_lock(self):
        call = "import subprocess; subprocess.run(['cargo', 'test', '--locked'])"
        self.rule.write_text(RULE + f"SEED_LOCK = {'0' * 64!r}\n")
        self.assertIn("first piece", "".join(self.faults(call)))
        (self.tree / "Cargo.lock").write_text("first")
        self.rule.write_text(RULE + f"SEED_LOCK = {hashlib.sha256(b'first').hexdigest()!r}\n")
        self.assertEqual(self.faults(call), [])

    def test_a_record_that_points_elsewhere_is_not_read(self):
        said = self.faults("import glob, os; os.symlink('/etc/passwd', glob.glob('.popcorn-cargo-*')[0] + '/refused.jsonl')")
        self.assertIn("tampered", "".join(said))

    def test_a_record_the_check_made_up_is_a_fault_and_not_a_crash(self):
        for made_up in ("open(p, 'w').write('{}')", "open(p, 'w').write('[1, 2, 3]')", "open(p, 'w').write('[' * 200000)", "open(p, 'wb').write(bytes([255]))",
                        "os.mkdir(p)", "os.mkfifo(p)"):
            with self.subTest(made_up):
                said = self.faults(f"import glob, os; p = glob.glob('.popcorn-cargo-*')[0] + '/refused.jsonl'; {made_up}")
                self.assertIn("tampered", "".join(said))


if __name__ == "__main__":
    unittest.main()
