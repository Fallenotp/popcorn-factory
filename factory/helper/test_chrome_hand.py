"""Drive both CLI entry points through a fake Chrome on its real pipe descriptors."""

import fcntl
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
HAND = HERE / "chrome_hand.py"
FRONT = "https://app.slack.com/client"
URL = FRONT + "/TLAB"
DOT_URL = URL + "/DDOT"
OTHER_URL = URL + "/COTHER"
SIGN_IN = "Slack needs you to sign in again."
TITLE = "Dot (DM) - Lab - Slack"
NUDGE = "Check the café marker and reply with KEEPER."
REPLY = "KEEPER STARTED"


def fake_chrome(args):
    assert args.count("--remote-debugging-pipe") == 1
    assert not any(arg.startswith(("--headless", "--remote-debugging-port",
                                   "--no-sandbox")) for arg in args)
    assert args[-1] in (URL, FRONT)
    assert os.environ["DISPLAY"] == ":94"
    profile = Path(next(a.split("=", 1)[1] for a in args
                        if a.startswith("--user-data-dir=")))
    draft, posted, sent_at, thread, focus = "", "", "", False, None
    events = []
    address, last_page = DOT_URL, None
    last_control, checks, pressed = None, 0, False
    sidebar_checks = 0

    def stamp():
        return datetime.now().strftime("Today at %I:%M:%S %p")

    def ranked_tree():
        nodes = {}

        def add(node_id, role, name="", parent=None, **extra):
            key = str(node_id)
            nodes[key] = {"nodeId": key, "ignored": False, "role": {"value": role},
                          "name": {"value": name}, "backendDOMNodeId": node_id,
                          **extra}
            if parent is not None:
                nodes[str(parent)].setdefault("childIds", []).append(key)

        add(1, "RootWebArea", TITLE, frameId="top")
        add(2, "list", "Dot (direct message, active)", 1)
        add(30, "iframe", "Other site", 1)
        add(31, "StaticText", "foreign content", 30, frameId="foreign")
        if posted:
            add(10, "listitem", parent=2)
            add(11, "button", "Owner", 10)
            add(12, "link", sent_at, 10)
            add(13, "StaticText", "short time", 12)
            add(14, "paragraph", parent=10)
            add(15, "StaticText", posted, 14)
            add(5, "button", "1 reply", 10)
        add(3, "textbox", "Message to Dot", 1,
            value={"value": draft}, properties=[
                {"name": "focused", "value": {"value": focus == 3}},
            ])
        add(4, "button", "Send now", 1, properties=[
            {"name": "disabled", "value": {"value": not bool(draft)}},
        ])
        if thread:
            add(20, "list", "Thread with Dot (direct message, 1 reply)", 1)
            suffix = ". Open in channel"
            add(21, "button", "Owner", 20)
            add(22, "link", sent_at + suffix, 20)
            add(23, "StaticText", posted, 20)
            add(24, "button", "Dot", 20)
            add(25, "link", stamp() + suffix, 20)
            add(26, "StaticText", REPLY, 20)
        return list(reversed(list(nodes.values())))

    coordinates = {3: (10, 60, 200, 100), 4: (160, 100, 180, 120),
                   5: (10, 30, 30, 50), 40: (10, 140, 30, 160)}
    with os.fdopen(3, "rb") as reader, os.fdopen(4, "wb", buffering=0) as writer:
        pending = b""
        while chunk := reader.read1(65536):
            *packets, pending = (pending + chunk).split(b"\0")
            for packet in packets:
                request = json.loads(packet)
                session = request.get("sessionId")
                result = {}
                method, params = request["method"], request.get("params", {})
                control = json.loads((profile / "control.json").read_text())
                if control.get("exit"):
                    return
                if args[-1] == FRONT:
                    events.append(method)
                    (profile / "events.json").write_text(json.dumps(events))
                    assert method == "Target.getTargets" and not session and params == {}
                    frames = control["bootstrap_targets"]
                    targets = frames[min(len(events) - 1, len(frames) - 1)]
                    response = {"id": request["id"], "result": {"targetInfos": targets}}
                    writer.write(json.dumps(response).encode() + b"\0")
                    continue
                if control != last_control:
                    last_control, checks, pressed = control, 0, False
                draft = control.get("draft", draft)
                page = control.get("page")
                if page != last_page:
                    address, last_page = page or DOT_URL, page
                current = control.get("url", address)
                after_press = control.get("auth_after_press") if pressed else None
                if after_press == "signed-out":
                    current = "https://slack.com/signin"
                title = control.get("title", TITLE if current.split("?")[0] == DOT_URL
                                    else control.get("other_title", "Home - Slack"))
                if current.endswith("/signin"):
                    title = "Sign in to Slack"
                if method in ("Target.getTargets", "Target.getTargetInfo"):
                    target = {"type": "page", "targetId": "tab", "url": current,
                              "title": title}
                    tabs = [] if control.get("closed") and not events else [target]
                    if control.get("extra_tab"):
                        tabs.insert(0, dict(target, targetId="extra", url=OTHER_URL,
                                            title="Other channel - Slack"))
                    result = ({"targetInfos": tabs} if method.endswith("Targets")
                              else {"targetInfo": target})
                elif method == "Target.createTarget":
                    assert params["url"] in (URL, DOT_URL), params
                    address = params["url"]
                    events.append("create")
                    result = {"targetId": "tab"}
                elif method == "Target.detachFromTarget":
                    pass
                elif method == "Target.attachToTarget":
                    assert params == {"targetId": "tab", "flatten": True}
                    result = {"sessionId": "session"}
                else:
                    assert session == "session", request
                    if method in ("Page.enable", "DOM.enable", "Accessibility.enable"):
                        pass
                    elif method == "Page.getFrameTree":
                        result = {"frameTree": {"frame": {"id": "top", "url": current,
                                  "loaderId": control.get("loader", "document")}}}
                    elif method == "Page.navigate":
                        assert params["url"] == DOT_URL, params
                        address = control.get("redirect", DOT_URL)
                        events.append("navigate")
                        result = {"frameId": "top", "loaderId": "navigated"}
                    else:
                        assert current.startswith("https://app.slack.com/"), request
                        if method == "DOM.getDocument":
                            assert params == {"depth": 0}
                            result = {"root": {"nodeId": 1}}
                        elif method == "DOM.querySelector":
                            assert params["nodeId"] == 1
                            checks += 1
                            challenge = (
                                control.get("challenge")
                                or after_press == "challenge"
                                or checks > control.get("challenge_after_checks", float("inf"))
                            )
                            result = {"nodeId": 99 if challenge else 0}
                        elif method == "DOM.querySelectorAll":
                            assert params == {"nodeId": 1, "selector": ".p-channel_sidebar a[href]"}
                            sidebar_checks += 1
                            sidebar = control.get("sidebar", [40, 41])
                            if sidebar_checks > 1:
                                sidebar = control.get("sidebar_recheck", sidebar)
                            result = {"nodeIds": sidebar}
                        elif method == "DOM.describeNode":
                            ident = params.get("nodeId", params.get("backendNodeId"))
                            if ident == 46:
                                ident = 40 if control.get("same_backend") else 47
                            href = {
                                40: "/client/TLAB/DDOT", 41: "/client/TLAB/CDOT",
                                42: "/client/TLAB/DDUP", 43: "/client/TAWAY/DFOREIGN",
                                44: "/client/TLAB/DNEAR", 45: "/client/TLAB/DDOT?next=elsewhere",
                                47: "/client/TLAB/DDOT",
                            }[ident]
                            result = {"node": {"backendNodeId": ident, "attributes": ["href", href],
                                               "children": [{"backendNodeId": 140}]}}
                        elif method == "DOM.scrollIntoViewIfNeeded":
                            assert params["backendNodeId"] == 40
                        elif method == "Accessibility.getFullAXTree":
                            assert current.split("?")[0] == DOT_URL, "full tree requested outside Dot's DM"
                            assert params == {"frameId": "top"}
                            result = {"nodes": ranked_tree()}
                        elif method == "Accessibility.getPartialAXTree":
                            ident = params["backendNodeId"]
                            if ident in (40, 42, 44, 47):
                                assert params["fetchRelatives"] is False
                                result = {"nodes": [{"nodeId": str(ident), "backendDOMNodeId": ident, "ignored": False,
                                                     "role": {"value": "link"},
                                                     "name": {"value": "Dot Assistant" if ident == 44 else "Dot"}}]}
                            else:
                                assert ident == 3, "looked at a channel or foreign chat"
                                result = {"nodes": [node for node in ranked_tree()
                                                    if node["backendDOMNodeId"] == ident]}
                        elif method == "DOM.getContentQuads":
                            rect = coordinates.get(params["backendNodeId"])
                            if rect:
                                x, y, right, bottom = rect
                                result = {"quads": [
                                    [x, y, right, y, right, bottom, x, bottom],
                                ]}
                            else:
                                result = {"quads": []}
                        elif method == "DOM.getNodeForLocation":
                            point = params["x"], params["y"]
                            result = {"frameId": "top",
                                      "backendNodeId": {(170, 110): 4, (20, 40): 5,
                                                        (20, 150): 140}
                                      [point]}
                        elif method == "DOM.focus":
                            focus = params["backendNodeId"]
                            assert focus == 3
                        elif method == "Input.dispatchKeyEvent":
                            assert focus == 3
                            assert params["type"] in ("keyDown", "keyUp")
                            if params["type"] == "keyDown":
                                draft += params["text"]
                                events.append("key")
                        elif method == "Input.dispatchMouseEvent":
                            assert params["button"] == "left"
                            assert params["clickCount"] == 1
                            point = params["x"], params["y"]
                            if point == (20, 150):
                                if params["type"] == "mouseReleased":
                                    address = control.get("redirect", DOT_URL)
                                    events.append("sidebar")
                            else:
                                events.append(params["type"])
                            if params["type"] == "mouseReleased":
                                if point == (20, 150):
                                    pass
                                elif point == (170, 110):
                                    pressed = True
                                    posted, draft, sent_at = draft, "", stamp()
                                else:
                                    assert point == (20, 40)
                                    assert posted
                                    thread = True
                                    address = DOT_URL + "?thread_ts=1"
                            else:
                                assert params["type"] == "mousePressed"
                        else:
                            raise AssertionError(method)
                (profile / "events.json").write_text(json.dumps(events))
                if (method == "Input.dispatchMouseEvent" and
                        params["type"] == "mouseReleased" and control.get("lose_click")):
                    continue
                response = {"id": request["id"], "result": result}
                if session:
                    response["sessionId"] = session
                writer.write(json.dumps(response).encode() + b"\0")


class ChromeHandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=HERE, prefix=".chrome-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.profile = self.root / "p"
        self.profile.mkdir()
        self.socket = self.root / "s" / "hand.sock"
        self.control()
        fake = self.root / "chrome"
        fake.write_text("#!/bin/sh\nexec " + shlex.join(
            [sys.executable, "-B", __file__]) + ' "$@"\n')
        fake.chmod(0o700)
        wrapper = self.root / "cua-driver"
        wrapper.write_text("#!/bin/sh\nexec " + shlex.join(
            [sys.executable, "-B", str(HAND)]) + ' "$@"\n')
        wrapper.chmod(0o700)
        settings = self.root / "settings.json"
        settings.write_text(json.dumps({"dot_name": "Dot", "sender_name": "Owner",
                                        "lock_dir": str(self.root / "lock")}))
        self.message = self.root / "message"
        self.message.write_text(NUDGE, encoding="utf-8")
        self.env = dict(os.environ, POPCORN_CHROME_SOCKET="s/hand.sock",
                        POPCORN_HELPER_SETTINGS=str(settings), DISPLAY=":94",
                        PATH=f"{self.root}{os.pathsep}{os.environ['PATH']}")
        self.start_server()
        self.addCleanup(self.stop_server)

    def start_server(self):
        self.server = subprocess.Popen(
            [sys.executable, "-B", str(HAND), "serve", "--profile", str(self.profile),
             "--socket", self.env["POPCORN_CHROME_SOCKET"], "--url", URL,
             "--chrome", str(self.root / "chrome"),
             "--settings", self.env["POPCORN_HELPER_SETTINGS"]],
            cwd=self.root, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        end = time.monotonic() + 5
        while not self.socket.exists() and self.server.poll() is None:
            self.assertLess(time.monotonic(), end, "socket did not appear")
            time.sleep(0.01)
        self.assertIsNone(self.server.poll(),
                          self.server.stderr.read() if self.server.poll() is not None
                          else None)

    def stop_server(self):
        if self.server.poll() is None:
            self.server.terminate()
        stdout, stderr = self.server.communicate(timeout=6)
        self.assertNotIn(NUDGE.encode(), stdout + stderr)
        self.assertNotIn(REPLY.encode(), stdout + stderr)

    def control(self, **data):
        (self.profile / "control.json").write_text(json.dumps(data))

    def run_hand(self, tool, args, ok=True, *, sign_in=None):
        p = subprocess.run([sys.executable, "-B", str(HAND), "call",
                            tool, json.dumps(args)], cwd=self.root, env=self.env,
                           capture_output=True, text=True, timeout=10)
        if sign_in is not None:
            self.assertEqual(p.returncode, 7, p.stdout + p.stderr)
            self.assertEqual(p.stdout.strip(), sign_in)
            self.assertEqual(p.stderr, "")
            return
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(p.stdout, "")
        return None

    def window(self):
        self.run_hand("ensure_dot", {})
        window, = self.run_hand("list_windows", {})["windows"]
        self.assertEqual((window["app_name"], window["title"]), ("Slack", TITLE))
        return {key: window[key] for key in ("pid", "window_id")}

    def snapshot(self, win, **kwargs):
        return self.run_hand("get_window_state", {**win, **kwargs})

    def slack(self, *args, code=0, stderr=None):
        p = subprocess.run([sys.executable, "-B", str(HERE / "slack_window.py"), *args],
                           cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        if stderr is not None:
            self.assertEqual(p.stderr, stderr)
        return json.loads(p.stdout) if code == 0 else p.stdout

    def events(self):
        return json.loads((self.profile / "events.json").read_text())

    def test_cold_generic_front_page_opens_configured_workspace(self):
        self.control(page="https://app.slack.com/client", other_title="Open Slack - Slack")
        self.slack("box")
        self.assertEqual(self.events(), ["create", "sidebar"])

    def test_open_discovers_once_then_recovers_directly_from_another_page(self):
        self.control(page=URL)
        self.assertEqual(self.slack("box"), {"empty": True})
        self.assertEqual(self.events(), ["sidebar"])
        saved = self.socket.parent / "dot-chat.json"
        self.assertEqual(json.loads(saved.read_text())["url"], DOT_URL)
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
        self.slack("box")
        self.assertEqual(self.events(), ["sidebar"])
        self.control(page=OTHER_URL, extra_tab=True, loader="reload")
        self.slack("box")
        self.assertEqual(self.events(), ["sidebar", "navigate"])

    def test_only_the_unique_exact_sidebar_dm_is_eligible(self):
        for sidebar in ([41, 43, 44, 45], [40, 42]):
            with self.subTest(sidebar=sidebar):
                self.control(page=URL, sidebar=sidebar)
                self.slack("box", code=1)
                self.assertEqual(self.events(), [])
        self.assertFalse((self.socket.parent / "dot-chat.json").exists())

    def test_sidebar_refresh_reuses_verified_backend_only(self):
        self.control(page=URL, sidebar=[40], sidebar_recheck=[46], same_backend=True)
        self.assertEqual(self.slack("box"), {"empty": True})
        self.assertEqual(self.events(), ["sidebar"])

    def test_sidebar_refresh_refuses_a_replaced_backend(self):
        self.control(page=URL, sidebar=[40], sidebar_recheck=[46])
        self.slack("box", code=1)
        self.assertEqual(self.events(), [])

    def test_sidebar_refresh_refuses_duplicates_before_clicking(self):
        self.control(page=URL, sidebar=[40], sidebar_recheck=[40, 42])
        self.slack("box", code=1)
        self.assertEqual(self.events(), [])

    def test_refuses_unverified_title_and_caller_address(self):
        self.control(page=URL, title="! Dot (DM) impostor - Lab - Slack")
        self.slack("deliver", str(self.message), "marker", code=1)
        self.assertEqual(self.events(), ["sidebar"])
        self.assertFalse((self.socket.parent / "dot-chat.json").exists())
        self.run_hand("ensure_dot", {"url": OTHER_URL}, ok=False)

    def test_saved_wrong_workspace_or_unsafe_address_is_never_used(self):
        self.slack("box")
        saved = self.socket.parent / "dot-chat.json"
        for url in ("https://app.slack.com/client/TAWAY/DDOT",
                    "https://app.slack.com.evil.test/client/TLAB/DDOT",
                    "https://app.slack.com/client/TLAB/CDOT",
                    DOT_URL + "?redirect=elsewhere"):
            with self.subTest(url=url):
                saved.write_text(json.dumps({"url": url}))
                self.control(page=OTHER_URL)
                output = self.slack("box", code=1)
                self.assertNotIn(url, output)
                self.assertEqual(self.events(), [])

    def test_reload_preserves_draft_and_next_attempt_does_not_press(self):
        self.slack("box")
        self.control(page=OTHER_URL, loader="reload", draft="Owner draft")
        self.assertIn("not empty", self.slack("deliver", str(self.message), "marker", code=3))
        self.assertEqual(self.events(), ["navigate"])
        self.assertIn("not empty", self.slack("box", code=3))
        self.assertEqual(self.events(), ["navigate"])

    def test_saved_chat_redirect_is_refused_before_any_input(self):
        self.slack("box")
        self.control(page=OTHER_URL, redirect=DOT_URL.replace("TLAB", "TAWAY"))
        self.slack("deliver", str(self.message), "marker", code=1)
        self.assertEqual(self.events(), ["navigate"])

    def test_navigation_uses_sender_lock(self):
        from popcorn_settings import dot_lock

        with dot_lock(self.root / "lock") as lock:
            self.assertIsNotNone(lock)
            self.slack("box", code=3)
            self.slack("last-reply", "--after", "1", "--message", str(self.message), code=3)
            self.assertFalse((self.profile / "events.json").exists())
            with subprocess.Popen(
                [sys.executable, "-B", str(HERE / "slack_window.py"), "box"],
                cwd=self.root, env=self.env, pass_fds=(lock,),
                stdout=subprocess.PIPE, text=True,
            ) as run:
                self.assertEqual(json.loads(run.communicate(timeout=10)[0]), {"empty": True})
                self.assertEqual(run.returncode, 0)

    def test_unread_bang_title_is_verified_for_navigation_and_reads(self):
        self.control(title="! " + TITLE)
        self.assertEqual(self.slack("box"), {"empty": True})
        win = self.run_hand("ensure_dot", {})
        self.assertEqual(self.snapshot(win)["window_title"], "! " + TITLE)
        self.assertEqual(self.events(), [])

    def test_each_chrome_operation_notices_auth_after_ensure_only_once(self):
        for tool, auth in (
            ("get_window_state", {"page": "https://slack.com/signin"}),
            ("type_text", {"challenge": True, "title": "Complete your check"}),
            ("click", {"challenge": True}),
        ):
            with self.subTest(tool=tool):
                self.control(draft="Owner draft")
                win = self.run_hand("ensure_dot", {})
                elements = self.snapshot(win)["elements"]
                box = next(e for e in elements if e["role"] == "AXTextArea")
                button = next(e for e in elements if e["label"] == "Send now")
                args = {
                    "get_window_state": win,
                    "type_text": {**win, "element_token": box["element_token"], "text": NUDGE},
                    "click": {**win, "element_token": button["element_token"]},
                }
                self.control(**auth)
                self.run_hand(tool, args[tool], sign_in=SIGN_IN)
                self.run_hand("ensure_dot", {}, sign_in="")
                for check, params in args.items():
                    self.run_hand(check, params, sign_in="")
                self.assertEqual(self.events(), [])
                self.control()
                self.assertIn("not empty", self.slack("box", code=3))
                self.assertEqual(self.events(), [])

    def test_sign_in_before_typing_is_reported_by_the_slack_caller(self):
        self.slack("box")
        self.control(challenge_after_checks=2)
        self.assertEqual(self.slack("deliver", str(self.message), "marker", code=7).strip(), SIGN_IN)
        self.assertEqual(self.slack("box", code=7), "")
        self.assertEqual(self.events(), [])

    def test_sign_in_during_readback_keeps_one_click_and_uncertain_receipt(self):
        for challenge, lose_click in (("signed-out", True), ("challenge", False)):
            with self.subTest(challenge=challenge):
                self.control(auth_after_press=challenge, lose_click=lose_click)
                unseen = self.slack("deliver", str(self.message), "marker", code=6,
                                    stderr=SIGN_IN + "\n")
                receipt = json.loads(unseen)
                self.assertIn("unseen_at", receipt)
                self.assertEqual(self.slack("last-reply", "--after", str(receipt["unseen_at"]),
                                            "--message", str(self.message), code=7), "")
                self.assertEqual(self.events(),
                                 ["key"] * len(NUDGE) + ["mousePressed", "mouseReleased"])
                self.stop_server()
                self.control()
                self.start_server()

    def test_auth_stops_old_and_restarted_helper_with_one_notice(self):
        self.control(page=URL, challenge=True)
        self.assertEqual(self.slack("deliver", str(self.message), "marker", code=7).strip(), SIGN_IN)
        self.stop_server()
        self.control(page="https://app.slack.com/signin")
        self.start_server()
        self.assertEqual(self.slack("box", code=7).strip(), "")
        self.assertEqual(self.slack("last-reply", "--after", "1", "--message", str(self.message),
                                    code=7).strip(), "")
        self.assertEqual(self.slack("deliver", str(self.message), "marker", code=7).strip(), "")
        self.assertEqual(self.events(), [])
        self.control()
        self.slack("box")
        self.control(page="https://app.slack.com/signin")
        self.assertEqual(self.slack("box", code=7).strip(), SIGN_IN)

    def test_saved_dm_survives_chrome_exit_closed_tab_and_app_landing(self):
        self.slack("box")
        self.control(exit=True)
        self.run_hand("list_windows", {}, ok=False)
        self.assertEqual(self.server.wait(timeout=6), 1)
        self.stop_server()
        self.control(page=URL, closed=True)
        self.start_server()
        self.slack("box")
        self.assertEqual(self.events(), ["create"])
        self.control(page="https://app.slack.com/client")
        self.slack("box")
        self.assertEqual(self.events(), ["create", "navigate"])

    def test_persistent_unit_boot_order_and_restart_limit(self):
        unit = (HERE.parent / "popcorn-chrome.service").read_text()
        for setting in ("After=popcorn-screen.service", "Requires=popcorn-screen.service",
                        "WantedBy=multi-user.target", "Restart=on-failure",
                        "StartLimitIntervalSec=60", "StartLimitBurst=3"):
            self.assertIn(setting, unit.splitlines())

    def test_deliver_once_and_read_reply_through_slack_window(self):
        self.assertEqual(self.slack("box"), {"empty": True})
        delivered = self.slack("deliver", str(self.message), "marker")
        self.assertTrue(delivered["pressed"])
        reply = self.slack("last-reply", "--after", str(delivered["at"]),
                           "--message", str(self.message))
        self.assertEqual(reply["text"], REPLY)
        self.assertEqual(self.events(),
                         ["key"] * len(NUDGE) + ["mousePressed", "mouseReleased"] * 2)

    def test_nonempty_box_is_left_alone(self):
        self.control(draft="Owner draft")
        self.assertIn("not empty", self.slack("box", code=3))
        self.assertIn("not empty",
                      self.slack("deliver", str(self.message), "marker", code=3))
        self.assertEqual(self.events(), [])

    def test_deliver_observes_post_after_lost_click_reply_without_retry(self):
        self.control(lose_click=True)
        self.assertTrue(self.slack("deliver", str(self.message), "marker")["pressed"])
        self.assertEqual(self.events(),
                         ["key"] * len(NUDGE) + ["mousePressed", "mouseReleased"])

    def test_click_with_lost_reply_is_a_fault_and_token_cannot_be_reused(self):
        self.control(draft="A draft", lose_click=True)
        win = self.window()
        send = next(e for e in self.snapshot(win)["elements"] if e["label"] == "Send now")
        args = {**win, "element_token": send["element_token"]}
        self.run_hand("click", args, ok=False)
        self.run_hand("click", args, ok=False)
        self.assertEqual(self.events(), ["mousePressed", "mouseReleased"])

    def test_snapshot_shape_permissions_and_stale_or_off_host_input(self):
        win = self.window()  # The helper sets permissions between bind and listen.
        self.assertEqual(stat.S_IMODE(self.socket.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.socket.stat().st_mode), 0o600)
        s = self.snapshot(win, max_elements=8000, include_screenshot=False)
        elements = s["elements"]
        box = next(e for e in elements if e["role"] == "AXTextArea")
        self.assertEqual(s["window_title"], TITLE)
        self.assertEqual(box["label"], "Message to Dot")
        self.assertEqual(box["frame"], {"x": 10, "y": 60, "w": 190, "h": 40})
        self.assertNotIn("foreign content", s["tree_markdown"])
        self.assertIn('AXTextArea "Message to Dot" = ""', s["tree_markdown"])
        self.assertEqual([e["order"] for e in elements], list(range(len(elements))))
        self.assertEqual(elements[box["parent_index"]]["depth"], box["depth"] - 1)

        def typing(el, ok=False):
            return self.run_hand("type_text", {**win, "text": NUDGE,
                                 "element_token": el["element_token"]}, ok=ok)

        fresh = next(e for e in self.snapshot(win)["elements"] if e["role"] == "AXTextArea")
        typing(box)
        self.control(loader="new-document")
        typing(fresh)
        back = next(e for e in self.snapshot(win)["elements"] if e["role"] == "AXTextArea")
        self.control(url="https://lab.slack.test.evil.test/chat")
        self.assertEqual(self.run_hand("list_windows", {})["windows"], [])
        self.run_hand("get_window_state", win, ok=False)
        typing(back)
        self.run_hand("Runtime.evaluate", {}, ok=False)
        self.run_hand("bootstrap-workspace", {}, ok=False)
        self.assertEqual(self.events(), [])

    def test_chrome_exit_ends_server_and_removes_socket(self):
        self.window()
        self.control(exit=True)
        self.run_hand("list_windows", {}, ok=False)
        self.server.wait(timeout=6)
        self.assertFalse(self.socket.exists())

    def test_stopping_server_closes_chrome_pipe(self):
        win = self.window()
        self.assertGreater(win["pid"], 0)
        self.stop_server()
        self.assertFalse(self.socket.exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(win["pid"], 0)


class WorkspaceBootstrapTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=HERE, prefix=".workspace-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.profile = self.root / "profile"
        self.profile.mkdir(mode=0o700)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.handoff = self.state / "workspace-url"
        self.fake = self.root / "chrome"
        self.fake.write_text("#!/bin/sh\nexec " + shlex.join(
            [sys.executable, "-B", __file__]) + ' "$@"\n')
        self.fake.chmod(0o700)
        self.env = dict(os.environ, DISPLAY=":94")
        self.env.pop("POPCORN_SLACK_WORKSPACE_URL", None)
        self.targets([self.target(DOT_URL)])

    @staticmethod
    def target(url, kind="page"):
        return {"type": kind, "url": url, "title": "PRIVATE WINDOW TITLE", "targetId": "private-target"}

    def targets(self, *frames):
        (self.profile / "control.json").write_text(json.dumps({"bootstrap_targets": frames}))

    def run_bootstrap(self, *extra, state=None, status=0):
        result = subprocess.run(
            [sys.executable, "-B", str(HAND), "bootstrap-workspace",
             "--profile", str(self.profile), "--state-dir", str(state or self.state),
             "--chrome", str(self.fake), *extra],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=12,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        output = result.stdout + result.stderr
        for private in ("TLAB", "TAWAY", "private.example", "DDOT", "PRIVATE WINDOW TITLE",
                        "private-target", "PRIVATEQUERY"):
            self.assertNotIn(private, output)
        if status == 0:
            self.assertEqual(result.stdout, "chrome_hand: workspace handoff created\n")
            self.assertEqual(result.stderr, "")
        else:
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.stderr, "chrome_hand: workspace bootstrap refused\n")

    def browser_was_opened(self):
        return (self.profile / "events.json").exists()

    def test_waits_for_one_distinct_workspace_and_only_writes_the_prefix(self):
        self.targets(
            [self.target("about:blank"), self.target(FRONT)],
            [self.target(DOT_URL + "/threads?secret=PRIVATEQUERY#tab"),
             self.target(OTHER_URL), self.target(FRONT + "/TAWAY/DOTHER", "iframe"),
             self.target("https://private.example/client/TAWAY/DOTHER")],
        )
        self.run_bootstrap()
        self.assertEqual(self.handoff.read_text(), URL + "\n")
        self.assertEqual(stat.S_IMODE(self.handoff.stat().st_mode), 0o600)
        self.assertEqual(self.handoff.stat().st_uid, os.getuid())
        self.assertEqual(list(self.state.iterdir()), [self.handoff])
        calls = json.loads((self.profile / "events.json").read_text())
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(set(calls), {"Target.getTargets"})

    def test_rejects_ambiguous_workspaces(self):
        self.targets([self.target(DOT_URL), self.target(FRONT + "/TAWAY/DOTHER")])
        self.run_bootstrap(status=1)
        self.assertTrue(self.browser_was_opened())
        self.assertFalse(self.handoff.exists())

    def test_rejects_sign_in_or_challenge_even_with_a_workspace_target(self):
        for auth in ("https://slack.com/signin#/signin",
                     "https://app.slack.com/client/TLAB/challenge",
                     URL + "#/login"):
            with self.subTest(auth=auth):
                self.targets([self.target(DOT_URL), self.target(auth)])
                self.run_bootstrap(status=1)
                self.assertFalse(self.handoff.exists())

    def test_origin_lookalikes_and_generic_start_fail_closed_on_timeout(self):
        self.targets([self.target(FRONT), self.target("http://app.slack.com/client/TLAB"),
                      self.target("https://app.slack.com:443/client/TLAB"),
                      self.target("https://owner@app.slack.com/client/TLAB"),
                      self.target("https://app.slack.com.private.example/client/TLAB"),
                      self.target(FRONT + "/TLAB%2FDDOT"),
                      self.target(FRONT + "/TL\tAB"),
                      self.target(FRONT + "/TAWAY", "service_worker")])
        self.run_bootstrap(status=1)
        self.assertTrue(self.browser_was_opened())
        self.assertFalse(self.handoff.exists())

    def test_preexisting_handoff_file_or_symlink_is_never_replaced(self):
        sentinel = self.root / "sentinel"
        sentinel.write_text("keep")
        self.handoff.symlink_to(sentinel)
        self.run_bootstrap(status=1)
        self.assertTrue(self.handoff.is_symlink())
        self.handoff.unlink()
        self.handoff.write_text("keep")
        self.handoff.chmod(0o600)
        self.run_bootstrap(status=1)
        self.assertFalse(self.browser_was_opened())
        self.assertEqual((self.handoff.read_text(), sentinel.read_text()), ("keep", "keep"))

    def test_refuses_unsafe_state_paths_and_concurrent_owner(self):
        link = self.root / "state-link"
        link.symlink_to(self.state, target_is_directory=True)
        self.run_bootstrap(state=link, status=1)
        self.run_bootstrap(state=self.root / "absent", status=1)
        self.state.chmod(0o755)
        self.run_bootstrap(status=1)
        self.state.chmod(0o700)
        fd = os.open(self.state, os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.run_bootstrap(status=1)
        finally:
            os.close(fd)
        self.assertFalse(self.browser_was_opened())
        self.assertFalse(self.handoff.exists())

    def test_refuses_a_locked_profile_before_launch(self):
        singleton = self.profile / "SingletonLock"
        singleton.symlink_to("chrome-lock-placeholder")
        self.run_bootstrap(status=1)
        self.assertTrue(singleton.is_symlink())
        self.assertFalse(self.browser_was_opened())
        self.assertFalse(self.handoff.exists())

    def test_existing_config_or_caller_address_refuses_before_launch(self):
        self.run_bootstrap("--url", FRONT + "/TAWAY", status=2)
        self.env["POPCORN_SLACK_WORKSPACE_URL"] = URL
        self.run_bootstrap(status=1)
        self.assertFalse(self.browser_was_opened())
        self.assertFalse(self.handoff.exists())


if __name__ == "__main__":
    if "--remote-debugging-pipe" in sys.argv:
        fake_chrome(sys.argv[1:])
    else:
        unittest.main()
