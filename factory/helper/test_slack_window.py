"""slack_window.py's contract, against a made-up Slack window. All message text here is invented."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import slack_window as w

TITLE = "example-helper (DM) - Lab - Slack"
MARKER = "Popcorn factory line"
NUDGE = f"On the {MARKER} do the thing. Answer with KEEPER."
ME, DOT = "Example Sender", "example-helper"
NOON = datetime(2026, 12, 25, 12, 0, 0).timestamp()

def at(h, m, s):
    return datetime(2026, 12, 25, h, m, s).timestamp()

SENT = at(1, 8, 19)

def msg(author, stamp, text, replies=0, thread=()):
    return {"author": author, "stamp": stamp, "text": text, "replies": replies, "thread": list(thread)}

def today(clock):
    return f"Today at {clock} AM"

class Slack:
    """Enough of cua-driver: list_windows, get_window_state, type_text, click."""
    def __init__(self, main=()):
        self.titles = [TITLE, "", ""]
        self.box = ""
        self.thread_box = ""
        self.main = list(main)
        self.open = None            # the message whose thread pane is showing
        self.opens = {}             # message index -> what a click on its replies button shows instead
        self.typed = []             # texts given to type_text
        self.clicks = []            # labels of clicked buttons
        self.typing = lambda text: text      # what lands in the box
        self.type_times_out = 0              # text appears only after this many more looks
        self.click_fails = False
        self.press_clears = True
        self.press_posts = True
        self.posted_as = (ME, lambda text: text)
        self.tree = ""
        self.thread_send_frame = {"x": 800, "y": 545, "w": 30, "h": 30}
        self.main_send = 1
        self.on_snapshot = lambda self: None
        self.now = NOON
        self._pending = None

    def sleep(self, seconds):
        self.now += seconds

    def call(self, tool, args, timeout=30):
        if tool == "list_windows":
            return json.dumps({"windows": [{"app_name": "Slack", "pid": 7, "window_id": i, "title": t}
                                           for i, t in enumerate(self.titles)]
                               + [{"app_name": "Notes", "pid": 8, "window_id": 99, "title": TITLE}]})
        assert args["pid"] == 7, args
        if tool == "get_window_state":
            if self._pending:
                self.type_times_out -= 1
                if self.type_times_out <= 0:
                    self.box, self._pending = self._pending, None
            self.on_snapshot(self)
            return json.dumps(self.snapshot(args["window_id"]))
        label = self.tokens[args["element_token"]]
        if tool == "type_text":
            assert label == "main-box", label
            self.typed.append(args["text"])
            if self.type_times_out:
                self._pending = self.typing(args["text"])
                raise subprocess.TimeoutExpired("cua-driver", timeout)
            self.box += self.typing(args["text"])
            return "{}"
        assert tool == "click", tool
        self.clicks.append(label)
        if label == "main-send" and self.press_posts:
            author, change = self.posted_as
            shown = datetime.fromtimestamp(self.now).strftime("%I:%M:%S %p").lstrip("0")
            self.main.append(msg(author, f"Today at {shown}", change(self.box)))
        if self.click_fails:
            raise subprocess.TimeoutExpired("cua-driver", timeout)
        if label == "main-send" and self.press_clears:
            self.box = ""
        if label.startswith("replies-"):
            n = int(label.split("-")[1])
            self.open = self.opens.get(n, self.main[n])
        return "{}"

    def snapshot(self, window_id):
        els, self.tokens = [], {}

        def add(depth, role, label=None, value=None, token=None, parent=1, frame=None, enabled=True):
            i = len(els)
            self.tokens[token or f"t{i}"] = token or f"t{i}"
            els.append({"element_index": i, "depth": depth, "role": role, "label": label, "value": value,
                        "element_token": token or f"t{i}", "parent_index": parent, "frame": frame,
                        "enabled": enabled})
            return i

        def entries(parent, messages, suffix, buttons):
            before = None
            for n, m in enumerate(messages):
                if m["author"] != before:
                    add(3, "AXButton", m["author"], parent=parent)
                    add(3, "AXStaticText", parent=parent)
                before = m["author"]
                link = add(3, "AXLink", m["stamp"] + suffix, parent=parent)
                add(4, "AXStaticText", "1:08 AM", "1:08 AM", parent=link)
                add(3, "AXStaticText", m["text"], m["text"], parent=parent)
                if not buttons and not n:
                    add(3, "AXStaticText", "2 replies", "2 replies", parent=parent)
                    add(3, "AXStaticText", "---", "---", parent=parent)
                if m["replies"] and buttons:
                    add(3, "AXButton", f"{m['replies']} replies" if m["replies"] > 1 else "1 reply",
                        token=f"replies-{n}", parent=parent)
                    add(3, "AXStaticText", "Last reply today", "Last reply today", parent=parent)

        add(0, "AXWindow", TITLE, parent=None)
        add(1, "AXWebArea", parent=0)
        lst = add(2, "AXList", "example-helper (direct message, active)")
        entries(lst, self.main, "", True)
        box = {"x": 100, "y": 500, "w": 400, "h": 40}
        add(2, "AXTextArea", "Message to example-helper", self.box or None, token="main-box", frame=box)
        if self.box:
            for k in range(self.main_send):
                add(2, "AXButton", "Send now", token="main-send" if not k else "main-send-2",
                    frame={"x": 460, "y": 545, "w": 30, "h": 30})
        if self.open:
            pane = add(2, "AXList", "Thread with examplehelper (direct message, away, 2 replies)")
            entries(pane, [self.open, *self.open["thread"]], ". Open in channel", False)
            add(3, "AXTextArea", "Reply to thread with example-helper", self.thread_box or None, parent=pane)
            tools = add(3, "AXToolbar", "Composer actions", parent=pane)
            add(4, "AXButton", "Send now", token="thread-send", parent=tools,
                frame=self.thread_send_frame)
        title = self.titles[window_id]
        return {"window_title": title, "elements": els, "tree_markdown": self.tree}

def parent(stamp="1:08:19", replies=2, thread=None, text=NUDGE, author=ME):
    if thread is None:
        thread = [msg(DOT, today("1:08:42"), "KEEPER STARTED one"),
                  msg(DOT, today("1:16:46"), "KEEPER STARTED two")]
    return msg(author, today(stamp), text, replies, thread)

class Base(unittest.TestCase):
    def run_main(self, slack, *argv):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(w, "call", slack.call), patch.object(w.time, "time", lambda: slack.now), \
                patch.object(w.time, "monotonic", lambda: slack.now), patch.object(w.time, "sleep", slack.sleep), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            settings = Path(tmp) / "settings.json"
            settings.write_text(json.dumps({"sender_name": ME, "dot_name": DOT,
                                            "lock_dir": str(Path(tmp) / "send-lock")}))
            code = w.main(["--settings", str(settings), *argv])
        return code, out.getvalue()

class SettingsTest(unittest.TestCase):
    def test_no_settings_refuses_before_even_listing_windows(self):
        out = io.StringIO()
        with (patch.dict(os.environ), patch.object(w, "call") as call,
              contextlib.redirect_stdout(out)):
            os.environ.pop("POPCORN_HELPER_SETTINGS", None)
            self.assertNotEqual(w.main(["box"]), 0)
        call.assert_not_called()
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertIn("POPCORN_HELPER_SETTINGS", out.getvalue())

    def test_invalid_settings_refuse_before_even_listing_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "settings.json"
            settings = {"sender_name": ME, "dot_name": DOT, "lock_dir": str(Path(tmp) / "send-lock")}
            invalid = [(key, value) for key, original in settings.items()
                       for value in (" " + original, original + " ")]
            invalid.extend(("lock_dir", path) for path in ("example/send-lock", "~/example/send-lock"))
            for key, value in invalid:
                out = io.StringIO()
                file.write_text(json.dumps({**settings, key: value}))
                with (self.subTest(key=key, value=value), patch.object(w, "call", return_value='{"windows": []}') as call,
                      contextlib.redirect_stdout(out)):
                    self.assertNotEqual(w.main(["--settings", str(file), "box"]), 0)
                    call.assert_not_called()
                    self.assertEqual(len(out.getvalue().splitlines()), 1)
                    self.assertIn(key, out.getvalue())

class DeliverTest(Base):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "out.txt"
        self.file.write_text(NUDGE + "\n")

    def deliver(self, slack):
        return self.run_main(slack, "deliver", str(self.file), MARKER)

    def refused(self, slack, clicks=()):
        code, out = self.deliver(slack)
        self.assertNotEqual(code, 0)
        self.assertNotIn('"pressed": true', out)
        self.assertEqual(slack.clicks, list(clicks))
        return out

    def test_types_presses_once_and_reports_the_press_time(self):
        s = Slack()
        code, out = self.deliver(s)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out.splitlines()), 1)
        report = json.loads(out)
        self.assertEqual(sorted(report), ["at", "pressed"])
        self.assertIs(report["pressed"], True)
        self.assertGreaterEqual(report["at"], NOON)
        self.assertEqual((s.typed, s.clicks), ([NUDGE], ["main-send"]))

    def test_text_that_keeps_appearing_after_the_call_timed_out(self):
        s = Slack()
        s.type_times_out = 60
        code, out = self.deliver(s)
        self.assertEqual(code, 0, out)
        self.assertEqual((len(s.typed), s.clicks), (1, ["main-send"]))

    def test_refuses_a_box_that_is_not_empty(self):
        s = Slack()
        s.box = "half a thought"
        self.refused(s)
        self.assertEqual(s.typed, [])

    def test_refuses_anything_but_an_exact_match(self):
        for landed in (lambda t: t[:-1], lambda t: t + " and", lambda t: t.replace("thing", "Thing")):
            s = Slack()
            s.typing = landed
            self.refused(s)

    def test_refuses_when_the_box_changes_just_before_the_press(self):
        s = Slack()

        def owner_types(s):
            if s.box:
                s.looks = getattr(s, "looks", 0) + 1
                if s.looks == 2:
                    s.box += " wait"
        s.on_snapshot = owner_types
        self.refused(s)

    def test_refuses_a_wrong_title(self):
        for titles in (["general (Channel) - Lab - Slack"], [TITLE, "! " + TITLE], ["", ""],
                       [TITLE, "Huddle - Slack"]):
            s = Slack()
            s.titles = titles
            self.refused(s)
            self.assertEqual(s.typed, [])

    def test_a_bang_prefixed_title_is_fine(self):
        s = Slack()
        s.titles = ["", "! " + TITLE]
        self.assertEqual(self.deliver(s)[0], 0)

    def test_refuses_when_the_title_changes_after_typing(self):
        s = Slack()

        def moved(s):
            if s.box:
                s.titles = ["general (Channel) - Lab - Slack"]
        s.on_snapshot = moved
        self.refused(s)

    def test_never_presses_the_thread_panes_send(self):
        s = Slack([parent()])
        s.open = s.main[0]
        s.main_send = 0
        self.refused(s)

    def test_two_main_send_buttons_is_a_refusal(self):
        s = Slack()
        s.main_send = 2
        self.refused(s)

    def test_an_unclear_press_is_a_failure_and_is_not_repeated(self):
        for clears, author, change in ((True, ME, None), (False, ME, None), (True, DOT, str), (True, ME, lambda x: x + " x")):
            s = Slack()
            s.press_clears = clears
            s.press_posts = change is not None
            s.posted_as = (author, change)
            self.refused(s, ["main-send"])

    def test_the_posted_message_is_the_proof(self):
        for field, value in (("press_clears", False), ("click_fails", True)):
            s = Slack([msg(ME, today("1:00:00"), NUDGE)])
            setattr(s, field, value)
            code, out = self.deliver(s)
            self.assertEqual((code, s.clicks), (0, ["main-send"]), out)

    def test_slack_may_reflow_whitespace(self):
        s = Slack()
        s.posted_as = (ME, lambda text: text.replace(" ", "\u00a0 ") + "\n")
        self.assertEqual(self.deliver(s)[0], 0)

    def test_does_not_press_when_that_message_is_already_there(self):
        s = Slack([msg(ME, "Today at 12:00:01 PM", NUDGE)])
        self.refused(s)

    def test_a_draft_seen_only_in_the_tree_is_not_empty(self):
        s = Slack()
        s.tree = '- [1] AXTextArea "Message to example-helper" = "half a thought" (Message to x)'
        self.refused(s)
        self.assertEqual(s.typed, [])

    def test_an_empty_string_in_the_tree_is_empty(self):
        s = Slack()
        s.tree = '- [1] AXTextArea "Message to example-helper" = "" (Message to x)'
        code, out = self.deliver(s)
        self.assertEqual(code, 0, out)

    def test_presses_only_the_main_send_when_both_are_there(self):
        s = Slack([parent()])
        s.open = s.main[0]
        s.thread_send_frame = {"x": 460, "y": 545, "w": 30, "h": 30}
        code, out = self.deliver(s)
        self.assertEqual((code, s.clicks), (0, ["main-send"]), out)

    def test_bad_files_type_nothing(self):
        for text in ("no marker here", NUDGE + "\nsecond line", "", "/" + NUDGE, NUDGE + "\tx"):
            self.file.write_text(text)
            s = Slack()
            self.refused(s)
            self.assertEqual(s.typed, [])

    def test_smart_punctuation_is_refused_before_looking_for_slack(self):
        cases = (
            ("'", "’", "straight apostrophe"),
            ('"', "”", "straight double quote"),
            ("--", "—", "two consecutive hyphens"),
            ("...", "…", "three consecutive dots"),
        )
        for unsafe, rewritten, reason in cases:
            with self.subTest(punctuation=unsafe):
                self.file.write_text(NUDGE + " " + unsafe + " and more")
                s = Slack()
                s.typing = lambda text: text.replace(unsafe, rewritten)
                with patch.object(w, "find_window", wraps=w.find_window) as find:
                    code, out = self.deliver(s)
                self.assertEqual((s.typed, s.box, s.clicks), ([], "", []))
                find.assert_not_called()
                self.assertEqual(code, 1, out)
                self.assertEqual(out.splitlines(),
                                 [f"refused: message contains {reason}"])

class BoxAndViewTest(Base):
    setUp, deliver = DeliverTest.setUp, DeliverTest.deliver
    SECRET = "zebra crossing"

    def busy(self, slack, clicks=()):
        code, out = self.deliver(slack)
        self.assertEqual(code, 3, out)
        self.assertNotIn(self.SECRET, out)
        self.assertEqual(slack.clicks, list(clicks))

    def test_words_already_in_the_box_are_left_exactly_alone(self):
        s = Slack()
        s.box = self.SECRET
        self.busy(s)
        self.assertEqual((s.typed, s.box), ([], self.SECRET))

    def test_words_appearing_while_typing_stop_it_at_once(self):
        s = Slack()
        s.typing = lambda text: text[:20] + self.SECRET
        self.busy(s)
        self.assertEqual(s.box, NUDGE[:20] + self.SECRET)
        self.assertLess(s.now - NOON, 10)

    def test_words_appearing_just_before_the_press_stop_the_press(self):
        s = Slack()

        def owner_types(s):
            if s.box:
                s.looks = getattr(s, "looks", 0) + 1
                if s.looks == 2:
                    s.box += " " + self.SECRET
        s.on_snapshot = owner_types
        self.busy(s)

    def test_a_partly_typed_message_is_not_mistaken_for_the_owners_words(self):
        s = Slack()
        s.typing = lambda text: ""
        whole = iter([NUDGE[:10], NUDGE[:11].replace(" ", "\u00a0"), NUDGE[:30], NUDGE])

        def typing_on(s):
            if s.typed:
                s.box = next(whole, s.box) if not s.clicks else s.box
        s.on_snapshot = typing_on
        code, out = self.deliver(s)
        self.assertEqual((code, s.clicks), (0, ["main-send"]), out)

    def check_box(self, value: str, tree: str, expected: int) -> None:
        s = Slack()
        s.box = value
        s.tree = f'- [1] AXTextArea "Message to {DOT}" = {json.dumps(tree)}'
        code, out = self.run_main(s, "box")
        self.assertEqual((s.box, s.typed, s.clicks), (value, [], []))
        self.assertEqual(code, expected, out)
        if expected == 0:
            self.assertEqual(json.loads(out), {"empty": True})

    def test_empty_box_with_one_browser_newline(self) -> None:
        for value in ("", "\n"):
            for tree in ("", "\n"):
                with self.subTest(value=value, tree=tree):
                    self.check_box(value, tree, 0)

    def test_drafts_in_either_view_block_the_box(self) -> None:
        for draft in ("x", " ", "\n\n", r"\n"):
            for blank in ("", "\n"):
                for value, tree in ((draft, draft), (draft, blank), (blank, draft)):
                    with self.subTest(value=value, tree=tree):
                        self.check_box(value, tree, 3)

    def test_the_box_look_reads_only(self):
        for held, expected in (("", 0), (self.SECRET, 3)):
            s = Slack()
            s.box = held
            code, out = self.run_main(s, "box")
            self.assertEqual((code, s.typed, s.clicks, s.box), (expected, [], [], held), out)
            self.assertNotIn(self.SECRET, out)

    def unseen(self, slack, clicks):
        code, out = self.deliver(slack)
        self.assertEqual(code, 6, out)
        self.assertGreaterEqual(json.loads(out)["unseen_at"], NOON)
        self.assertEqual(slack.clicks, clicks)

    def test_a_press_that_cannot_be_seen_says_unseen_not_failed(self):
        s = Slack([msg(DOT, today("1:00:00"), "old talk, scrolled up")])
        s.press_posts = False
        self.unseen(s, ["main-send"])

    def test_any_fault_after_the_press_is_still_unseen(self):
        s = Slack()

        def broken(s):
            if s.clicks:
                raise KeyError("depth")
        s.on_snapshot = broken
        self.unseen(s, ["main-send"])

    def test_our_text_gone_from_the_box_before_the_press_may_have_been_sent(self):
        s = Slack()

        def owner_sends(s):
            if s.box:
                s.looks = getattr(s, "looks", 0) + 1
                if s.looks == 2:
                    s.box = ""
        s.on_snapshot = owner_sends
        self.unseen(s, [])


class LastReplyTest(Base):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "out.txt"
        self.file.write_text(NUDGE + "\n")

    def ask(self, slack, after=SENT + 0.4, code=None):
        code_args = ["--code", code] if code is not None else []
        status, out = self.run_main(slack, "last-reply", "--after", str(after),
                                    "--message", str(self.file), *code_args)
        return status, json.loads(out) if status == 0 else None

    def newest(self, slack, **kwargs):
        code, out = self.ask(slack, **kwargs)
        self.assertEqual(code, 0, out)
        return out

    def test_newest_dot_reply_in_our_thread_with_the_author_carried(self):
        s = Slack([parent()])
        self.assertEqual(self.newest(s), {"ts": str(int(at(1, 16, 46))), "text": "KEEPER STARTED two"})
        self.assertEqual(s.clicks, ["replies-0"])
        self.assertEqual(s.typed, [])

    def test_an_already_open_right_thread_needs_no_click(self):
        s = Slack([parent()])
        s.open = s.main[0]
        self.assertEqual(self.newest(s)["text"], "KEEPER STARTED two")
        self.assertEqual(s.clicks, [])

    def test_the_owners_messages_never_count(self):
        thread = [msg(DOT, today("1:08:42"), "KEEPER STARTED one"),
                  msg(ME, today("1:20:00"), "KEEPER this is mine"),
                  msg(ME, today("1:21:00"), "KEEPER also mine, author not repeated")]
        s = Slack([parent(thread=thread), msg(ME, today("1:30:00"), "KEEPER mine too")])
        self.assertEqual(self.newest(s)["text"], "KEEPER STARTED one")

    def test_a_later_job_is_not_read(self):
        other = parent("1:33:40", 1, [msg(DOT, today("1:34:00"), "KEEPER STARTED other job")])
        s = Slack([parent(), other])
        s.open = other
        self.assertEqual(self.newest(s)["text"], "KEEPER STARTED two")
        self.assertEqual(s.clicks, ["replies-0"])

    def test_a_wrong_thread_parent_is_not_trusted(self):
        wrong = parent("1:33:40", 1, [msg(DOT, today("1:34:00"), "KEEPER STARTED other job")])
        for shown in (wrong, parent(author=DOT), parent(text="some other words")):
            s = Slack([parent()])
            s.opens = {0: shown}
            code, out = self.ask(s)
            self.assertNotEqual(code, 0)
            self.assertIsNone(out)

    def test_our_message_must_be_ours_marked_and_near_ts(self):
        for main in ([], [parent(author=DOT)], [parent(text="lunch?")], [parent("1:07:00")], [parent("1:09:30")]):
            code, out = self.ask(Slack(main))
            self.assertNotEqual(code, 0)
            self.assertIsNone(out)

    def test_only_the_exact_text_is_our_message(self):
        for text in (f"{MARKER} is what I mean", NUDGE + " and more", NUDGE[:-1]):
            code, _ = self.ask(Slack([parent(text=text)]))
            self.assertNotEqual(code, 0)
        other = parent("1:08:18", 1, [msg(DOT, today("1:30:00"), "KEEPER other")], f"{MARKER} by hand")
        s = Slack([other, parent("1:08:22")])
        self.assertEqual(self.newest(s)["text"], "KEEPER STARTED two")

    def test_the_same_text_twice_is_a_refusal(self):
        code, _ = self.ask(Slack([parent(), parent("1:08:30")]))
        self.assertNotEqual(code, 0)

    def test_a_main_list_reply_counts_only_until_the_owners_next_message(self):
        ours = parent(replies=0, thread=[])
        before = msg(DOT, today("1:09:30"), "KEEPER from before")
        later = [msg(ME, today("1:10:00"), "another question"), msg(DOT, today("1:11:00"), "KEEPER other")]
        self.assertEqual(self.newest(Slack([before, ours, *later])), {"reply": None})
        mine = msg(DOT, today("1:09:00"), "KEEPER ours")
        self.assertEqual(self.newest(Slack([ours, mine, *later]))["text"], "KEEPER ours")

    def test_a_main_list_reply_needs_no_thread(self):
        s = Slack([parent(), msg(DOT, today("1:09:00"), "KEEPER here")])
        s.opens = {0: parent(text="some other words")}  # the thread cannot be read
        self.assertEqual(self.newest(s)["text"], "KEEPER here")
        self.assertEqual(s.clicks, [])

    def test_reply_code_must_be_whole_and_may_touch_punctuation(self):
        wrong = ["KEEPER xK7M4QX", "KEEPER K7M4QX2", "KEEPER éK7M4QX",
                 "KEEPER another code H3QP7R", "KEEPER ready\nK7M4QX"]
        for ending in ("K7M4QX.", "K7M4QX,", "k7m4qx", "[K7M4QX]"):
            with self.subTest(ending=ending):
                right = f"KEEPER ready {ending}"
                replies = [msg(DOT, today(f"1:11:{i:02}"), body)
                           for i, body in enumerate([right, *wrong])]
                replies.extend([msg(ME, today("1:12:00"), "KEEPER K7M4QX"),
                                msg(DOT, today("1:13:00"), "Ready K7M4QX")])
                self.assertEqual(self.newest(Slack([parent(thread=replies)]), code="K7M4QX")["text"],
                                 right)
                main = [parent(replies=0), msg(ME, today("1:10:00"), "later ask")]
                self.assertEqual(self.newest(Slack([*main, *replies]), code="K7M4QX")["text"], right)
                self.assertEqual(self.newest(Slack([*main, *replies[1:]]), code="K7M4QX"),
                                 {"reply": None, "missing_code": True})

    def test_an_unreadable_thread_is_never_no_reply(self):
        s = Slack([parent()])
        s.opens = {0: parent(text="some other words")}
        code, out = self.ask(s)
        self.assertNotEqual(code, 0)
        self.assertIsNone(out)

    def test_clicks_only_our_replies_button_when_two_share_a_second(self):
        other = parent(replies=1, thread=[msg(DOT, today("1:09:00"), "KEEPER other")], text="by hand")
        s = Slack([other, parent()])
        self.assertEqual(self.newest(s)["text"], "KEEPER STARTED two")
        self.assertEqual(s.clicks, ["replies-1"])

    def test_no_replies_yet(self):
        s = Slack([parent(replies=0, thread=[])])
        self.assertEqual(self.newest(s), {"reply": None})
        self.assertEqual(s.clicks, [])

    def test_a_reply_in_the_main_list_counts(self):
        s = Slack([parent(replies=0, thread=[]), msg(DOT, today("1:09:00"), "KEEPER here")])
        self.assertEqual(self.newest(s)["text"], "KEEPER here")

    def test_what_is_not_proof(self):
        thread = [msg(DOT, today("1:08:19"), "KEEPER not later than ts"),
                  msg(DOT, today("1:09:00"), "KEEPERS no"),
                  msg(DOT, today("1:09:01"), "working on it KEEPER"),
                  msg(DOT, "Dec 24th at 1:10:00 AM", "KEEPER unknown date form"),
                  msg(DOT, "Today at 11:59:00 PM", "KEEPER stale today, in the future")]
        self.assertEqual(self.newest(Slack([parent(thread=thread)])), {"reply": None})

    def test_yesterday_across_midnight(self):
        sent = datetime(2026, 12, 24, 23, 59, 0).timestamp()
        thread = [msg(DOT, "Today at 12:00:30 AM", "KEEPER after midnight")]
        ours = msg(ME, "Yesterday at 11:59:00 PM", NUDGE, 1, thread)
        self.assertEqual(self.newest(Slack([ours]), after=sent)["ts"], str(int(at(0, 0, 30))))

    def test_wrong_title_reads_nothing(self):
        s = Slack([parent()])
        s.titles = ["general (Channel) - Lab - Slack"]
        code, out = self.ask(s)
        self.assertNotEqual(code, 0)
        self.assertEqual((out, s.clicks), (None, []))

if __name__ == "__main__":
    unittest.main()
