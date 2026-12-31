import contextlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from chrome_hand import Fault
import workspace_surface_proof as proof
from workspace_surface_proof import SurfaceHand, allowed_document, check_snapshot


WORKSPACE = "https://app.slack.com/client/TTEST"


def tab(url=WORKSPACE, target="example"):
    return {
        "targetId": target,
        "type": "page",
        "url": url,
        "title": "Same fixture title",
    }


class Fixture(SurfaceHand):
    def __init__(self):
        super().__init__(
            None,
            "app.slack.com",
            SimpleNamespace(launcher=WORKSPACE, workspace="TTEST"),
        )
        self.target = "example"
        self.pages = [tab()]
        self.chat_marker = False
        self.sidebar_marker = True
        self.commands = []

    def target_info(self):
        return self.pages[0]

    def cdp(self, name, unused=True, **params):
        self.commands.append(name)
        if name == "Target.getTargets":
            return {"targetInfos": self.pages}
        if name == "DOM.querySelector":
            return {
                "nodeId": {
                    ".p-channel_sidebar a[href]": self.sidebar_marker,
                    "input[type=password], iframe[src*='captcha'], "
                    "#challenge-form, [data-qa='sign_in_form']": False,
                }.get(params["selector"], self.chat_marker)
            }
        if name == "Page.getFrameTree":
            return {
                "frameTree": {
                    "frame": {
                        "id": "frame",
                        "loaderId": "load",
                        "url": self.pages[0]["url"],
                    }
                }
            }
        if name == "DOM.getDocument":
            return {"root": {"nodeId": 1}}
        raise AssertionError("unexpected protocol command")


class SurfaceTests(unittest.TestCase):
    def setUp(self):
        self.hand = Fixture()
        self.hand.pipe = SimpleNamespace(revision=0)

    def test_exact_non_chat_landing_has_structural_and_document_evidence(self):
        first = self.hand.attest()
        self.assertEqual(first, self.hand.attest())
        self.assertNotIn("Accessibility.getFullAXTree", self.hand.commands)

    def test_same_title_different_routes_are_not_accepted(self):
        self.hand.pages = [tab(), tab(WORKSPACE + "/DOTHER", "other")]
        with self.assertRaises(Fault):
            self.hand.attest()
        self.assertNotIn("DOM.getDocument", self.hand.commands)

    def test_redirect_inputs_fail_before_collecting_page_content(self):
        for route in (
            WORKSPACE + "/DOTHER",
            WORKSPACE + "/COTHER",
            WORKSPACE.replace("TTEST", "TOTHER"),
            WORKSPACE + "?redirect=1",
            WORKSPACE + "#signin",
            "https://app.slack.com/signin",
            "https://example.invalid/not-slack",
        ):
            with self.subTest(route=route):
                self.hand.pages = [tab(route)]
                with self.assertRaises(Fault):
                    self.hand.attest()
                self.assertNotIn("Accessibility.getFullAXTree", self.hand.commands)

    def test_canonical_route_with_chat_dom_or_no_workspace_shell_refuses(self):
        self.hand.chat_marker = True
        with self.assertRaises(Fault):
            self.hand.attest()
        self.hand.chat_marker = False
        self.hand.sidebar_marker = False
        with self.assertRaises(Fault):
            self.hand.attest()

    def test_redirect_after_attestation_fails_finder_guard(self):
        self.hand.start_document = self.hand.attest()
        self.hand.pages = [tab(WORKSPACE + "/COTHER")]
        with self.assertRaises(Fault):
            self.hand.checked_root(self.hand.target_info())

    def test_only_exact_workspace_dm_hands_off_after_finder_navigation(self):
        self.hand.start_document = self.hand.attest()
        with patch("chrome_hand.Hand.wait_for_dm") as wait:
            with self.assertRaises(Fault):
                self.hand.wait_for_dm("https://app.slack.com/client/TOTHER/DOTHER")
            wait.assert_not_called()
            self.assertIsNotNone(self.hand.start_document)
            self.hand.wait_for_dm(WORKSPACE + "/DDOT")
            wait.assert_called_once_with(WORKSPACE + "/DDOT")
        self.assertIsNone(self.hand.start_document)


class ReplyTests(unittest.TestCase):
    LIST = {"role": "AXList", "label": "Dot (direct message, active)", "depth": 1}
    BOX = {
        "role": "AXTextArea",
        "label": "Message to Dot",
        "depth": 1,
        "frame": {"x": 10, "y": 80, "w": 200, "h": 20},
        "value": "private draft",
    }
    DOT = {
        "role": "AXButton",
        "label": "Dot",
        "depth": 2,
        "frame": {"x": 12, "y": 30, "w": 25, "h": 12},
    }
    TIMES = {"role": "AXLink", "label": "December 11 at 10:32:45 AM", "depth": 2}
    BODY = {"role": "AXStaticText", "label": "fixture reply", "depth": 2}

    def read(self, entries):
        return check_snapshot(
            {"elements": [self.LIST, *entries, self.BOX]}, "Owner", "Dot"
        )

    def test_older_visible_reply_needs_no_receipt_or_code(self):
        self.assertEqual(
            self.read([self.DOT, self.TIMES, self.BODY]),
            {"dot_box_visible": True, "dot_reply_visible": True},
        )

    def test_known_sender_after_dot_does_not_hide_visible_reply(self):
        self.assertTrue(
            self.read(
                [
                    self.DOT,
                    self.TIMES,
                    self.BODY,
                    {**self.DOT, "label": "Owner"},
                    self.TIMES,
                    self.BODY,
                ]
            )["dot_reply_visible"]
        )

    def test_refuses_missing_author_or_out_of_context_content(self):
        for entries in (
            [self.TIMES, self.BODY],
            [{**self.DOT, "label": "Somebody"}, self.TIMES, self.BODY],
            [{**self.DOT, "frame": None}, self.TIMES, self.BODY],
            [self.DOT, self.TIMES, {**self.BODY, "depth": 3}],
            [self.DOT, self.TIMES, self.BODY, self.TIMES, self.BODY],
            [self.DOT, self.TIMES, {**self.BODY, "label": "2 replies"}],
        ):
            with self.subTest(entries=entries):
                self.assertFalse(self.read(entries)["dot_reply_visible"])


class RequestTests(unittest.TestCase):
    def test_only_expected_url_in_same_frame_can_be_continued(self):
        allowed = (WORKSPACE, WORKSPACE + "/")
        request = {
            "frameId": "main",
            "resourceType": "Document",
            "request": {"url": WORKSPACE, "method": "GET"},
        }
        self.assertTrue(allowed_document(request, "main", allowed))
        self.assertFalse(
            allowed_document({**request, "frameId": "child"}, "main", allowed)
        )
        for url in (
            WORKSPACE + "/DOTHER",
            WORKSPACE + "#signin",
            "https://app.slack.com/client/TOTHER",
        ):
            blocked = {**request, "request": {"url": url, "method": "GET"}}
            self.assertFalse(allowed_document(blocked, "main", allowed))


class AttachedEntryTests(unittest.TestCase):
    def test_attached_entry_uses_actual_shared_lock_and_private_browser_mask(self):
        original = os.umask(0o077)
        self.addCleanup(os.umask, original)
        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parent
        ) as scratch:
            state = Path(scratch)
            lock = state / "fixture-lock"
            settings = state / "helper-settings.json"
            settings.write_text(
                json.dumps(
                    {"sender_name": "Owner", "dot_name": "Dot", "lock_dir": str(lock)}
                )
            )
            (state / "workspace-url").write_text(WORKSPACE + "\n")
            seen = []

            def snapshot(_dot):
                mask = os.umask(0o077)
                os.umask(mask)
                seen.append((stat.S_IMODE(lock.stat().st_mode), mask))
                return {
                    "elements": [
                        ReplyTests.LIST,
                        ReplyTests.DOT,
                        ReplyTests.TIMES,
                        ReplyTests.BODY,
                        ReplyTests.BOX,
                    ]
                }

            output = io.StringIO()
            with (
                patch.object(proof, "STATE", state),
                patch.object(proof, "attached_snapshot", side_effect=snapshot),
                patch.object(sys, "argv", ["proof", "attached"]),
                contextlib.redirect_stdout(output),
            ):
                code = proof.main()
            self.assertEqual(code, 0)
            self.assertEqual(seen, [(0o710, 0o077)])
            self.assertFalse(lock.exists())
            self.assertTrue(json.loads(output.getvalue())["dot_reply_visible"])
