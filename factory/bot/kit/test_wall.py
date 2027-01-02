"""A plan's tests are written by an AI. They must not reach the keys, the chat or the network."""
import importlib.util
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("popcorn_gate", Path(__file__).resolve().parents[2] / "gate.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)


class WallTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name).resolve() / "tree"
        self.tree.mkdir()
        self.outside = self.tree.parent / "key"
        self.outside.write_text("secret")

    def test_linux_shows_the_command_only_the_system_and_its_own_folder(self):
        with patch.object(gate.sys, "platform", "linux"):
            words = gate.walled(["python3", "x.py"], self.tree)
        self.assertIn("--unshare-all", words)
        shown = [words[i + 1] for i, word in enumerate(words) if word in ("--bind", "--ro-bind", "--ro-bind-try")]
        self.assertEqual(shown, ["/usr", "/etc/alternatives", "/etc/ld.so.cache", str(self.tree)])
        self.assertEqual(words[words.index("--") + 1:], ["python3", "x.py"])

    @unittest.skipUnless(sys.platform == "linux" and gate.network_block_works(), "needs a Linux wall")
    def test_a_hostile_test_reaches_nothing(self):
        door = self.tree.parent / "chat.sock"
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(str(door)); server.listen()
        (self.tree / "x.py").write_text(f"""
import os, socket, sys
bad = [p for p in ({str(self.outside)!r}, {str(door)!r}, "/home", "/root", "/var", "/etc/passwd") if os.path.exists(p)]
bad += [p for p in os.listdir("/proc") if p.isdigit() and int(p) > 20]
for kind, where in ((socket.AF_UNIX, {str(door)!r}), (socket.AF_INET, ("1.1.1.1", 443))):
    s = socket.socket(kind); s.settimeout(3)
    try: s.connect(where); bad.append(where)
    except OSError: pass
try: open("/usr/popcorn-x", "w"); bad.append("wrote /usr")
except OSError: pass
open("made-here", "w").write("fine")
sys.exit(repr(bad) if bad else 0)
""")
        self.assertIsNone(gate.run_done("python3 x.py", self.tree))
        self.assertTrue((self.tree / "made-here").exists())
        self.assertIn("could not start", gate.run_done("no-such-program", self.tree))

    def test_when_the_wall_is_asked_for_a_broken_wall_never_runs_the_test_open(self):
        (self.tree / "x.py").write_text("open('ran', 'w')")
        with patch.object(gate, "network_block_works", return_value=False), \
                patch.object(gate, "walled", side_effect=lambda argv, cwd: ["/no/such/wall", *argv]):
            self.assertIn("could not start", gate.run_done("python3 x.py", self.tree, must_wall=True))
        self.assertFalse((self.tree / "ran").exists())

    def test_a_failing_test_still_says_why(self):
        (self.tree / "x.py").write_text("raise SystemExit('not built yet')")
        self.assertIn("not built yet", gate.run_done("python3 x.py", self.tree))


if __name__ == "__main__":
    unittest.main()
