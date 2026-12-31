"""Prove the helper gives its private-pipe child a normal exit before signaling."""

import argparse
import contextlib
import io
import os
import shlex
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import chrome_hand

HERE = Path(__file__).resolve().parent


def stub(profile, unresponsive):
    def term(_sig, _frame):
        (profile / "term.receipt").touch()
        if not unresponsive:
            raise SystemExit(0)

    signal.signal(signal.SIGTERM, term)
    (profile / "started.receipt").touch()
    with os.fdopen(3, "rb") as reader:
        if reader.read():
            raise SystemExit("unexpected command on shutdown pipe")
    (profile / "eof.receipt").touch()
    if unresponsive:
        while True:
            time.sleep(1)
    time.sleep(.25)
    (profile / "normal-exit.receipt").touch()


class ChromeShutdownTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=HERE, prefix=".shutdown-test-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.chrome = self.root / "chrome"
        self.chrome.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, "-B", __file__]) + ' "$@"\n')
        self.chrome.chmod(0o700)
        self.profile = self.root / "profile"
        self.profile.mkdir(mode=0o700)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)

    def wait_for_stub(self):
        until = time.monotonic() + 3
        while not (self.profile / "started.receipt").exists():
            self.assertLess(time.monotonic(), until, "stub did not start")
            time.sleep(.01)

    def test_eof_allows_normal_exit_before_term(self):
        with chrome_hand.launch(str(self.chrome), self.profile, "about:blank", lambda: True) as pipe:
            self.wait_for_stub()
        self.assertTrue(pipe.ended())
        self.assertTrue((self.profile / "eof.receipt").exists())
        self.assertTrue((self.profile / "normal-exit.receipt").exists())
        self.assertFalse((self.profile / "term.receipt").exists())

    def test_hung_child_is_signaled_then_reaped_within_the_budget(self):
        with patch.multiple(chrome_hand, create=True, CHROME_CLOSE_WAIT=.4, CHROME_TERM_WAIT=.25):
            with chrome_hand.launch(str(self.chrome), self.profile, "unresponsive", lambda: True) as pipe:
                self.wait_for_stub()
                started = time.monotonic()
        self.assertLess(time.monotonic() - started, 1.9)
        self.assertTrue(pipe.ended())
        self.assertTrue((self.profile / "eof.receipt").exists())
        self.assertTrue((self.profile / "term.receipt").exists())
        self.assertFalse((self.profile / "normal-exit.receipt").exists())

    def test_bootstrap_refuses_to_publish_when_profile_lock_survives_exit(self):
        selected = False
        options = argparse.Namespace(profile=self.profile, state_dir=self.state, chrome=str(self.chrome))
        command = [str(HERE / "chrome_hand.py"), "bootstrap-workspace",
                   "--profile", str(options.profile), "--state-dir", str(options.state_dir),
                   "--chrome", options.chrome]
        stderr = io.StringIO()
        stdout = io.StringIO()
        can_check_path = chrome_hand.require_absent

        def check_path(directory, name):
            if name == "SingletonLock" and selected:
                raise chrome_hand.Fault("synthetic lock observation")
            can_check_path(directory, name)

        def find(_pipe):
            nonlocal selected
            selected = True
            return "https://app.slack.com/client/TTEST"

        with (patch.object(sys, "argv", command),
              patch.object(chrome_hand.signal, "signal"),
              patch.object(chrome_hand, "find_workspace", side_effect=find),
              patch.object(chrome_hand, "require_absent", side_effect=check_path),
              contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(stdout)):
            status = chrome_hand.main()
        self.assertEqual(status, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "chrome_hand: workspace bootstrap refused\n")
        self.assertEqual(list(self.state.iterdir()), [])

    def test_stop_while_receiving_a_request_does_not_dispatch_it(self):
        server = MagicMock()
        server.accept.return_value = (MagicMock(), "")
        pipe = MagicMock()
        pipe.ended.return_value = False
        pipe.broken = False
        options = argparse.Namespace(profile=self.profile, socket=self.state / "chrome.sock",
                                     chrome=str(self.chrome), url="https://app.slack.com/client", settings=None)
        with (patch.object(chrome_hand.signal, "signal") as handlers,
              patch.object(chrome_hand, "listener", return_value=contextlib.nullcontext(server)),
              patch.object(chrome_hand, "launch", return_value=contextlib.nullcontext(pipe)),
              patch.object(chrome_hand, "Hand") as hand,
              patch.object(chrome_hand, "receive") as receive):
            def request(_conn):
                handlers.call_args_list[0].args[1](signal.SIGTERM, None)
                return {"tool": "list_windows", "args": {}}

            receive.side_effect = request
            hand.return_value.call.return_value = {}
            self.assertEqual(chrome_hand.serve(options), 0)
        hand.return_value.call.assert_not_called()

    def test_service_gives_the_helper_exclusive_initial_shutdown_control(self):
        unit = (HERE.parent / "popcorn-chrome.service").read_text()
        self.assertIn("KillMode=mixed\n", unit)
        stop_timeout = int(unit.split("TimeoutStopSec=", 1)[1].splitlines()[0])
        self.assertGreaterEqual(stop_timeout, chrome_hand.CHROME_CLOSE_WAIT + chrome_hand.CHROME_TERM_WAIT + 4)


if __name__ == "__main__":
    if "--remote-debugging-pipe" in sys.argv:
        path = next(item.split("=", 1)[1] for item in sys.argv if item.startswith("--user-data-dir="))
        stub(Path(path), sys.argv[-1] == "unresponsive")
    else:
        unittest.main()
