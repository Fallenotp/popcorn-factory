"""Only a DOM-owned hit may press. Read each Slack row once, never its controls."""
import os
import subprocess
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

import chrome_hand as chrome
import slack_window as slack


class ClickTest(unittest.TestCase):
    def setUp(self):
        self.hand = chrome.Hand(Mock(), "example.test")
        self.hand.same_document = Mock()
        self.hand.quads = Mock(return_value=[
            [818, 698, 854, 698, 854, 726, 818, 726]
        ])
        self.hit = {"frameId": "top", "backendNodeId": 12}
        icon = {"backendNodeId": 11, "children": [{"backendNodeId": 12}]}
        button = {"backendNodeId": 10, "children": [icon]}
        self.hand.cdp = Mock(side_effect=lambda method, **kw: {
            "DOM.getNodeForLocation": self.hit,
            "DOM.describeNode": {"node": button},
        }[method])

    def test_hidden_plane_inside_button_gets_one_press(self):
        self.hand.click(10, {10}, ("top",))
        self.hand.pipe.exchange.assert_called_once()
        events = self.hand.pipe.exchange.call_args.args[0]
        self.assertEqual([p["type"] for _, p in events],
                         ["mousePressed", "mouseReleased"])

    def test_notice_and_neighbour_never_get_a_press(self):
        for name, node, frame in (("notice", 20, "top"), ("neighbour", 21, "top"),
                                  ("other frame", 12, "sub")):
            with self.subTest(name=name), self.assertRaises(chrome.Fault):
                self.hit.update(backendNodeId=node, frameId=frame)
                self.hand.click(10, {10}, ("top",))
        self.hand.pipe.exchange.assert_not_called()

    def test_click_reason_reaches_caller(self):
        why = "the element does not own its click point"
        result = subprocess.CompletedProcess([], 1, "", "chrome_hand: " + why + "\n")
        with patch.dict(os.environ, POPCORN_CHROME_SOCKET="fixture"), \
                patch.object(subprocess, "run", return_value=result), \
                self.assertRaisesRegex(slack.Refused, why):
            slack.call("click", {})


class ReaderTest(unittest.TestCase):
    def test_nested_messages_and_carried_author(self):
        rows = []

        def add(depth, role, label=None):
            rows.append(dict(depth=13 + depth, role="AX" + role, label=label,
                             element_token=str(len(rows))))

        add(0, "List", "Chat")
        add(1, "Button", "Date divider")
        add(2, "StaticText", "Date divider")
        add(1, "Group")
        add(2, "Group")
        add(3, "Button", "Sender")
        add(4, "StaticText", "Sender")
        add(3, "StaticText", " ")
        add(3, "Link", "Dec 28th at 11:07:00 PM")
        add(4, "StaticText", "11:07 PM")
        add(3, "Group", "status")
        add(4, "Group")
        add(3, "Group")
        add(4, "StaticText", "Invented question")
        add(5, "Group", "Invented question")
        reply_token = str(len(rows))
        add(3, "Button", "1 reply")
        add(4, "StaticText", "1 reply")
        add(3, "Group")
        add(4, "StaticText", "Last reply")
        add(1, "Group")
        add(2, "Group")
        add(3, "Button", "Robot")
        add(3, "StaticText", " ")
        add(3, "Link", "Yesterday at 1:00:01 PM. Open in channel")
        add(3, "Group")
        add(4, "StaticText", "Invented answer")
        add(1, "Group")
        add(2, "Group")
        add(3, "Group")
        add(4, "Link", "Today at 1:00:02 AM. Open in channel")
        add(5, "StaticText", "1:00 AM")
        add(3, "Group")
        add(4, "StaticText", "KEEPER ")
        add(4, "Group")
        add(5, "StaticText", "ready")
        add(1, "Toolbar")
        add(2, "Button", "Reply")
        add(1, "TextArea")
        add(2, "StaticText", "draft")
        add(0, "List", "Another list")
        now = datetime(2027, 1, 1, 1, 2).timestamp()
        with patch.object(slack.time, "time", return_value=now), \
                patch.object(slack, "ME", "Sender", create=True), \
                patch.object(slack, "DOT", "Robot", create=True):
            messages = slack.entries({"elements": rows}, "Chat")
            self.assertFalse(slack.ours_in(messages[:1], "Invented question", now))
        self.assertEqual([(m["author"], m["text"]) for m in messages], [
            ("Sender", "Invented question"), ("Robot", "Invented answer"),
            ("Robot", "KEEPER ready"),
        ])
        self.assertEqual(messages[0]["replies"], reply_token)
        self.assertEqual(messages[0]["t"], datetime(2026, 12, 28, 23, 7).timestamp())
        self.assertEqual(messages[-1]["t"], now - 118)
