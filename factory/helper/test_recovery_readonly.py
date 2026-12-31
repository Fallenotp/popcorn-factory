"""Filesystem-free profile guard checks for read-only reviewers."""

import contextlib
import errno
import os
import stat
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import chrome_hand as hand


class RecoveryReadOnlyTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.link = SimpleNamespace(
            st_mode=stat.S_IFLNK | 0o777,
            st_uid=os.geteuid(),
            st_dev=3,
            st_ino=7,
            st_ctime_ns=12,
        )
        self.stat = stack.enter_context(
            patch.object(hand.os, "stat", return_value=self.link)
        )
        self.read = stack.enter_context(
            patch.object(hand.os, "readlink", return_value="fixture-host-123")
        )
        stack.enter_context(
            patch.object(hand.socket, "gethostname", return_value="fixture-host")
        )
        self.process = stack.enter_context(
            patch.object(hand.os, "pidfd_open", create=True)
        )
        self.close = stack.enter_context(patch.object(hand.os, "close"))

    def test_dead_local_owner_is_eligible(self):
        self.process.side_effect = ProcessLookupError(errno.ESRCH, "fixture")
        self.assertIsNotNone(hand.singleton_state(3))
        self.process.assert_called_once_with(123)

    def test_live_owner_and_permission_failure_refuse(self):
        self.process.return_value = 42
        with self.assertRaises(hand.Fault):
            hand.singleton_state(3)
        self.close.assert_called_once_with(42)
        self.process.side_effect = PermissionError(errno.EPERM, "fixture")
        with self.assertRaises(hand.Fault):
            hand.singleton_state(3)

    def test_foreign_or_malformed_refuses_before_checking_process(self):
        for value in (
            "foreign-123",
            "fixture-host-0",
            "fixture-host-01",
            "fixture-host-+4",
        ):
            self.read.return_value = value
            with self.assertRaises(hand.Fault):
                hand.singleton_state(3)
        self.process.assert_not_called()

    def test_changed_lock_inode_refuses(self):
        self.process.side_effect = ProcessLookupError(errno.ESRCH, "fixture")
        self.stat.side_effect = (
            self.link,
            SimpleNamespace(**{**vars(self.link), "st_ino": 8}),
        )
        with self.assertRaises(hand.Fault):
            hand.singleton_state(3)
