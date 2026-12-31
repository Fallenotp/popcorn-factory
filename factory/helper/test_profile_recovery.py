import contextlib
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

import chrome_hand as hand


class SpawnObserved(Exception):
    pass


class ProfileRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temp.cleanup)
        self.profile = Path(temp.name) / "profile"
        self.profile.mkdir(mode=0o700)
        self.lock = self.profile / "SingletonLock"
        self.local = f"{socket.gethostname()}-12345"
        self.spawn = patch.object(hand.os, "posix_spawnp", side_effect=SpawnObserved)
        self.spawn = self.spawn.start()
        self.addCleanup(patch.stopall)

    def launch(self):
        with hand.launch("fixture", self.profile, "about:blank", lambda: False):
            self.fail("fixture spawn must stop before launching Chrome")

    def test_absent_lock_permits_normal_launch(self):
        with self.assertRaises(SpawnObserved):
            self.launch()

    def test_stale_local_pid_permits_ordinary_launch_without_modifying_lock(self):
        self.lock.symlink_to(self.local)
        old = self.lock.lstat()
        with patch.object(
            hand.os,
            "pidfd_open",
            create=True,
            side_effect=ProcessLookupError(3, "fixture gone"),
        ):
            with self.assertRaises(SpawnObserved):
                self.launch()
        self.assertEqual(self.lock.lstat(), old)
        self.assertEqual(os.readlink(self.lock), self.local)

    def test_live_pid_refuses_even_when_its_identity_is_unknown(self):
        self.lock.symlink_to(self.local)
        with patch.object(
            hand.os,
            "pidfd_open",
            create=True,
            side_effect=lambda *_: os.open(os.devnull, os.O_RDONLY),
        ):
            with self.assertRaises(hand.Fault):
                self.launch()
        self.spawn.assert_not_called()

    def test_uncertain_process_refuses(self):
        self.lock.symlink_to(self.local)
        with patch.object(
            hand.os, "pidfd_open", create=True, side_effect=PermissionError
        ):
            with self.assertRaises(hand.Fault):
                self.launch()
        self.spawn.assert_not_called()

    def test_foreign_host_refuses(self):
        self.lock.symlink_to("fixture-foreign-host-12345")
        with self.assertRaises(hand.Fault):
            self.launch()
        self.spawn.assert_not_called()

    def test_malformed_pid_refuses(self):
        self.lock.symlink_to(f"{socket.gethostname()}-0")
        with self.assertRaises(hand.Fault):
            self.launch()
        self.spawn.assert_not_called()

    def test_non_symlink_lock_refuses(self):
        self.lock.touch()
        with self.assertRaises(hand.Fault):
            self.launch()
        self.spawn.assert_not_called()

    def test_lock_changes_between_checks_refuse(self):
        self.lock.symlink_to(self.local)
        with (
            patch.object(
                hand.os,
                "pidfd_open",
                create=True,
                side_effect=ProcessLookupError(3, "fixture gone"),
            ),
            patch.object(
                hand.os,
                "readlink",
                side_effect=[self.local, f"{socket.gethostname()}-54321"],
            ),
            self.assertRaises(hand.Fault),
        ):
            self.launch()
        self.spawn.assert_not_called()

    def test_pid_reuse_between_checks_refuses(self):
        self.lock.symlink_to(self.local)
        with patch.object(
            hand.os,
            "pidfd_open",
            create=True,
            side_effect=[
                ProcessLookupError(3, "fixture gone"),
                os.open(os.devnull, os.O_RDONLY),
            ],
        ):
            with self.assertRaises(hand.Fault):
                self.launch()
        self.spawn.assert_not_called()

    def test_profile_replacement_is_refused(self):
        alternate = self.profile.with_name("alternative")
        alternate.mkdir(mode=0o700)
        original = hand.existing_directory
        paths = iter((self.profile, alternate))

        @contextlib.contextmanager
        def observed(_path):
            with original(next(paths)) as fd:
                yield fd

        with patch.object(hand, "existing_directory", side_effect=observed):
            with self.assertRaises(hand.Fault):
                self.launch()
        self.spawn.assert_not_called()
