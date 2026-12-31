"""One-shot private proof. The installed helper has no attestation operation."""

import fcntl
import json
import math
import os
import re
import signal
import socket
import stat
import sys
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import chrome_hand as chrome
from popcorn_settings import dot_lock
from slack_window import same_words

STATE = Path(__file__).resolve().parents[2] / "state"
PROFILE = Path("/var/lib/popcorn/browser-profile")
CHROME = "/usr/bin/google-chrome"
HAND_SOCKET = "hand.sock"
SETTINGS_FILE = "helper-settings.json"
CHAT_MARKER = ".p-message_pane, [data-qa='message_input'], [contenteditable='true']"
DRAFTS = '.p-channel_sidebar [data-qa="channel_sidebar_pdrafts"]'
START_WAIT = 18
STABLE_INTERVAL = 0.25
MONTH = (
    "Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?"
    "|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
)
DISPLAY_TIME = re.compile(
    rf"(?:(?:Today|Yesterday|(?:[A-Z][a-z]+, )?(?:{MONTH}) \d{{1,2}}"
    r"(?:st|nd|rd|th)?(?:, \d{4})?) at )?\d{1,2}:\d{2}(?::\d{2})? (?:AM|PM)"
    r"(?:\. Open in channel)?"
)
REPLY_COUNT = re.compile(r"\d+ repl(?:y|ies)")


def allowed_document(parameters: dict, frame: str, allowed: tuple[str, ...]) -> bool:
    request = parameters.get("request", {})
    return (
        parameters.get("frameId") == frame
        and parameters.get("resourceType") == "Document"
        and request.get("method") == "GET"
        and request.get("url") in allowed
    )


class DocumentGuard:
    """Restrict only the one-shot target's document requests at request time."""

    def __init__(self, hand: chrome.Hand, landing: str):
        self.pipe = hand.pipe
        self.read_packet = self.pipe.read
        self.session = hand.session
        self.frame = hand.cdp("Page.getFrameTree")["frameTree"]["frame"]["id"]
        self.allowed = (landing, landing + "/")
        self.pipe.read = self.read
        hand.cdp(
            "Fetch.enable",
            patterns=[
                {
                    "urlPattern": "*",
                    "resourceType": "Document",
                    "requestStage": "Request",
                }
            ],
        )

    def admit_dot(self, address: str) -> None:
        self.allowed = (*self.allowed[:2], address)

    def read(self, deadline: float) -> dict:
        packet = self.read_packet(deadline)
        if packet.get("method") != "Fetch.requestPaused":
            return packet
        if packet.get("sessionId") != self.session:
            raise chrome.Fault("proof navigation failed")
        details = packet["params"]
        request = details["requestId"]
        if not isinstance(request, str) or not 0 < len(request) <= 128:
            raise chrome.Fault("proof navigation failed")
        permit = allowed_document(details, self.frame, self.allowed)
        self.pipe.serial += 1
        params = {"requestId": request}
        if not permit:
            params["errorReason"] = "BlockedByClient"
        record = {
            "id": self.pipe.serial,
            "method": "Fetch.continueRequest" if permit else "Fetch.failRequest",
            "params": params,
            "sessionId": self.session,
        }
        data = json.dumps(record).encode() + b"\0"
        while data:
            self.pipe.ready(self.pipe.writer, False, deadline)
            data = data[os.write(self.pipe.writer, data) :]
        if not permit:
            raise chrome.Fault("unexpected document request blocked")
        return packet


class SurfaceHand(chrome.Hand):
    start_document = None
    guard = None
    saved_dm = None
    opened_drafts = False

    def cdp(self, method: str, page: bool = True, **params):
        if self.start_document is not None and method == "Page.navigate":
            address = params.get("url")
            if (
                not self.guard
                or self.dot.read().get("url") != address
                or chrome.dm_url(address, self.dot.workspace) != address
            ):
                raise chrome.Fault("workspace Dot transition refused")
            self.guard.admit_dot(address)
        return super().cdp(method, page, **params)

    def ready_sidebar(self, document, root):
        document, selection = super().ready_sidebar(document, root)
        address = selection[2]
        if self.start_document is not None:
            if not self.guard or chrome.dm_url(address, self.dot.workspace) != address:
                raise chrome.Fault("workspace Dot transition refused")
            self.guard.admit_dot(address)
        return document, selection

    def has_sidebar(self, root: int) -> bool:
        return any(self.cdp("DOM.querySelector", nodeId=root, selector=selector)["nodeId"]
                   for selector in (chrome.SIDEBAR, chrome.DM_ROWS))

    def non_chat_ready(self, root: int) -> bool:
        if not self.has_sidebar(root) or self.cdp(
            "DOM.querySelector", nodeId=root, selector=CHAT_MARKER
        )["nodeId"]:
            return False
        return not self.opened_drafts or all(
            self.cdp("DOM.querySelector", nodeId=root, selector=selector)["nodeId"]
            for selector in ('.p-drafts_page', DRAFTS + '[class*="selected"]')
        )

    def landing(self, tab: dict) -> bool:
        if tab["type"] != "page" or chrome.auth_page(tab):
            return False
        address = tab["url"].removesuffix("/")
        home = self.dot.launcher.rstrip("/")
        if address == home:
            return True
        return bool(self.saved_dm and address != self.saved_dm
                    and not self.dot.matches_title(tab.get("title", ""))
                    and re.fullmatch(re.escape(home) + r"/[CDG][A-Z0-9]+", address))

    def landing_tab(self) -> dict:
        pages = super().tabs()
        if any(chrome.auth_page(tab) for tab in pages):
            raise chrome.SignIn()
        if len(pages) != 1 or not self.landing(pages[0]):
            raise chrome.Fault("workspace start refused")
        return pages[0]

    def tabs(self) -> list[dict]:
        if self.start_document is not None:
            return [self.landing_tab()]
        return super().tabs()

    def _surface(self, tab: dict) -> tuple:
        if tab["targetId"] != self.target or not self.landing(tab):
            raise chrome.Fault("workspace start refused")
        document, root = super().checked_root(tab)
        if tab["url"].rstrip("/") == self.dot.launcher.rstrip("/"):
            if not self.non_chat_ready(root):
                raise chrome.Fault("workspace shell is not non-chat")
        self.same_document(document)
        last = self.landing_tab()
        if last["targetId"] != self.target or last["url"] != document[2]:
            raise chrome.Fault("workspace start changed")
        return document, root

    def attest(self) -> tuple:
        tab = self.landing_tab()
        return self._surface(tab)[0]

    def checked_root(self, tab: dict) -> tuple:
        if self.start_document is None:
            return super().checked_root(tab)
        document, root = self._surface(tab)
        if document != self.start_document:
            raise chrome.Fault("workspace start changed")
        return document, root

    def wait_for_dm(self, url: str) -> None:
        if self.start_document is not None:
            if chrome.dm_url(url, self.dot.workspace) != url:
                raise chrome.Fault("workspace Dot transition refused")
            self.start_document = None
        super().wait_for_dm(url)

    def open_drafts(self, document: tuple, root: int) -> None:
        ids = self.cdp("DOM.querySelectorAll", nodeId=root, selector=DRAFTS)["nodeIds"]
        if len(ids) != 1:
            raise chrome.Fault("unique Slack drafts control required")
        node = self.cdp("DOM.describeNode", nodeId=ids[0], depth=-1)["node"]
        if chrome.attributes(node).get("data-qa") != "channel_sidebar_pdrafts":
            raise chrome.Fault("drafts control changed")
        owners = {e["backendNodeId"] for e in chrome.descendants(node)}
        self.same_document(document)
        self.click(node["backendNodeId"], owners, document)

    def start_from_landing(self) -> None:
        self.pipe.deadline = time.monotonic() + START_WAIT
        pages = super().tabs()
        if len(pages) != 1 or pages[0]["url"] != "about:blank":
            raise chrome.Fault("expected one fresh proof tab")
        self.attach(pages[0]["targetId"], pages)
        landing = self.dot.launcher.rstrip("/")
        self.saved_dm = self.dot.read().get("url")
        if not self.saved_dm or chrome.dm_url(self.saved_dm, self.dot.workspace) != self.saved_dm:
            raise chrome.Fault("verified Dot destination required")
        self.opened_drafts = False
        previous = None
        self.guard = DocumentGuard(self, landing)
        result = self.cdp("Page.navigate", url=landing)
        if result.get("errorText") or result.get("isDownload"):
            raise chrome.Fault("workspace navigation refused")
        while time.monotonic() < self.pipe.deadline:
            candidate, previous = previous, None
            tab = self.target_info()
            if tab["url"] in ("", "about:blank"):
                time.sleep(0.05)
                continue
            if chrome.auth_page(tab):
                raise chrome.SignIn()
            on_dot = tab["url"].removesuffix("/") == self.saved_dm
            if not on_dot and not self.landing(tab):
                raise chrome.Fault("workspace navigation redirected")
            try:
                document, root = super().checked_root(tab)
            except chrome.DocumentChanged:
                time.sleep(0.05)
                continue
            if on_dot:
                if (not self.opened_drafts and self.dot.matches_title(tab["title"])
                        and self.has_sidebar(root) and self.cdp(
                            "DOM.querySelector", nodeId=root, selector=".p-message_pane"
                        )["nodeId"]):
                    self.open_drafts(document, root)
                    self.opened_drafts = True
                time.sleep(0.15)
                continue
            if tab["url"].rstrip("/") == landing:
                if not self.non_chat_ready(root):
                    time.sleep(0.1)
                    continue
            elif self.opened_drafts:
                raise chrome.Fault("drafts did not open the non-chat workspace")
            count = candidate[1] if candidate and candidate[0] == document else 0
            if count >= 1 and self.attest() != document:
                raise chrome.Fault("workspace start changed")
            if count >= 2:
                self.start_document = document
                return
            previous = document, count + 1
            time.sleep(STABLE_INTERVAL)
        raise chrome.Fault("workspace readiness elapsed")


def visible_frame(element: dict) -> tuple[float, float, float, float] | None:
    box = element.get("frame")
    if not isinstance(box, dict):
        return None
    x, y, width, height = (box.get(key) for key in ("x", "y", "w", "h"))
    if not all(
        type(n) in (int, float) and math.isfinite(n) for n in (x, y, width, height)
    ):
        return None
    if width <= 0 or height <= 0 or x < 0 or y < 0:
        return None
    return x, y, width, height


def visible_dot_reply(elements: list[dict], box: tuple, sender: str, dot: str) -> bool:
    main = re.compile(rf"{re.escape(dot)} \(direct message(?:, [^\r\n]+)?\)")
    starts = [
        i
        for i, row in enumerate(elements)
        if row["role"] == "AXList" and main.fullmatch(row.get("label") or "")
    ]
    if len(starts) != 1:
        return False
    start = starts[0]
    depth = elements[start]["depth"]
    messages = []
    pending_authors = []
    for e in elements[start + 1 :]:
        if e["depth"] <= depth:
            break
        if e["depth"] != depth + 1:
            continue
        role, label = e["role"], e.get("label") or ""
        if role == "AXButton" and label in (sender, dot):
            frame = visible_frame(e)
            if (
                frame
                and frame[1] + frame[3] <= box[1]
                and box[0] <= frame[0] < box[0] + box[2]
            ):
                pending_authors.append(label)
            else:
                pending_authors.append(None)
        elif role == "AXLink" and DISPLAY_TIME.fullmatch(label):
            author = pending_authors[0] if len(pending_authors) == 1 else None
            messages.append([author, False])
            pending_authors.clear()
        elif (
            role == "AXStaticText"
            and messages
            and not pending_authors
            and label.strip()
            and not REPLY_COUNT.fullmatch(label)
        ):
            messages[-1][1] = True
    if pending_authors:
        return False
    for author, has_body in reversed(messages):
        if author != sender:
            return author == dot and has_body
    return False


def private_file(directory: int, name: str, limit: int) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as file:
        info = os.fstat(file.fileno())
        if not (
            stat.S_ISREG(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and 0 < info.st_size <= limit
        ):
            raise chrome.Fault("private proof input refused")
        data = file.read(limit + 1)
        latest = os.fstat(file.fileno())
        if len(data) != info.st_size or latest.st_mtime_ns != info.st_mtime_ns:
            raise chrome.Fault("private proof input changed")
        return data


@dataclass(frozen=True)
class Message:
    identity: tuple[str, str, str]
    rendered: bool
    replies: dict | None


def groups(rows: list[dict], title: str) -> list[list[dict]]:
    indexes = [
        i for i, row in enumerate(rows)
        if row["role"] == "AXList" and re.fullmatch(title, row.get("label") or "")
    ]
    if not indexes:
        return []
    if len(indexes) != 1:
        raise chrome.Fault("ambiguous Slack message list")
    start = indexes[0]
    depth = rows[start]["depth"]
    result = []
    for row in rows[start + 1:]:
        if row["depth"] <= depth:
            break
        if row["depth"] == depth + 1:
            result.append([])
        if result:
            result[-1].append(row)
    return result


def message(group: list[dict]) -> Message | None:
    level = group[0]["depth"] + 2
    stamps = [
        i for i, e in enumerate(group) if e["depth"] == level
        and e["role"] == "AXLink" and DISPLAY_TIME.fullmatch(e.get("label") or "")
    ]
    if len(stamps) != 1:
        return None
    index = stamps[0]
    authors = [e for e in group[:index]
               if e["depth"] == level and e["role"] == "AXButton"]
    if len(authors) != 1 or not authors[0].get("label"):
        return None
    author = authors[0]
    timestamp = group[index]
    stamp = timestamp["label"].removesuffix(". Open in channel")
    text = []
    button = None
    for e in group[index + 1:]:
        label = e.get("label") or ""
        if e["depth"] == level and e["role"] == "AXButton" and REPLY_COUNT.fullmatch(label):
            if button is not None:
                raise chrome.Fault("duplicate reply controls")
            button = e
        if (button is None and e["role"] == "AXStaticText" and e["depth"] == level + 1
                and e.get("parent_index") != timestamp.get("element_index", -1)
                and not REPLY_COUNT.fullmatch(label) and not DISPLAY_TIME.fullmatch(label)):
            text.append(label)
    body = same_words(" ".join(text))
    if not body:
        return None
    return Message((author["label"], stamp, body), bool(visible_frame(author)), button)


def latest_parent(rows: list[dict], dot: str) -> Message | None:
    title = rf"{re.escape(dot)} \(direct message(?:, [^\r\n]+)?\)"
    for group in reversed(groups(rows, title)):
        if any(e["role"] == "AXButton" and REPLY_COUNT.fullmatch(e.get("label") or "")
               for e in group):
            found = message(group)
            if not found or not found.replies:
                raise chrome.Fault("cannot verify latest parent")
            return found
    return None


def thread_matches(rows: list[dict], dot: str, parent: Message) -> tuple[bool, bool]:
    name = re.escape(dot.replace("-", ""))
    blocks = groups(rows, rf"Thread with {name} \(direct message(?:, [^\r\n]+)?\)")
    messages = [m for block in blocks if (m := message(block)) is not None]
    if not messages or messages[0].identity != parent.identity:
        return False, False
    reply = next((m for m in reversed(messages[1:]) if m.identity[0] == dot), None)
    return True, bool(reply and reply.rendered)


def check_snapshot(snapshot: dict, sender: str, dot: str) -> dict:
    elements = snapshot["elements"]
    boxes = [
        row
        for row in elements
        if row["role"] == "AXTextArea" and row.get("label") == f"Message to {dot}"
    ]
    box = visible_frame(boxes[0]) if len(boxes) == 1 else None
    parent = latest_parent(elements, dot)
    reply = (thread_matches(elements, dot, parent)[1] if parent
             else bool(box and visible_dot_reply(elements, box, sender, dot)))
    return {
        "dot_box_visible": box is not None,
        "dot_reply_visible": bool(box and reply),
    }


def attached_call(tool: str, args: dict) -> dict:
    if tool not in {"ensure_dot", "get_window_state"}:
        raise chrome.Fault("proof accepts only read-only helper calls")
    return _socket_call(tool, args)


def _socket_call(tool: str, args: dict) -> dict:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(26)
        client.connect(str(STATE / HAND_SOCKET))
        chrome.send(client, {"tool": tool, "args": args})
        packet = chrome.receive(client)
    if set(packet) == {"sign_in"} and type(packet["sign_in"]) is bool:
        raise chrome.SignIn()
    if set(packet) != {"result"} or not isinstance(packet["result"], dict):
        raise chrome.Fault("verified Dot read refused")
    return packet["result"]


def read_thread(dot_chat: chrome.DotChat, window: dict, call, open_reply) -> dict:
    def picture() -> dict:
        shot = call("get_window_state", {**window, "max_elements": chrome.MAX_ELEMENTS})
        if not dot_chat.matches_title(shot["window_title"]):
            raise chrome.Fault("verified Dot title changed")
        return shot

    end = time.monotonic() + 12
    while True:
        shot = picture()
        rows = shot["elements"]
        parent = latest_parent(rows, dot_chat.name)
        if parent:
            break
        if time.monotonic() >= end:
            raise chrome.Fault("no verified reply control")
        time.sleep(0.4)
    if thread_matches(rows, dot_chat.name, parent)[1]:
        return shot
    fresh = picture()["elements"]
    current = latest_parent(fresh, dot_chat.name)
    if not current or current.identity != parent.identity:
        raise chrome.Fault("latest parent changed")
    if not thread_matches(fresh, dot_chat.name, current)[0]:
        button = current.replies
        if (not button or not button.get("enabled") or not visible_frame(button)
                or not re.fullmatch(r"[1-9]\d* repl(?:y|ies)", button["label"])):
            raise chrome.Fault("reply control not ready")
        open_reply(button["element_token"])
    end = time.monotonic() + 15
    while True:
        time.sleep(0.5)
        shot = picture()
        rows = shot["elements"]
        current = latest_parent(rows, dot_chat.name)
        if current and current.identity != parent.identity:
            raise chrome.Fault("latest parent changed")
        if current and thread_matches(rows, dot_chat.name, current)[1]:
            return shot
        if time.monotonic() >= end:
            raise chrome.Fault("verified Dot reply missing")


def attached_snapshot(dot_chat: chrome.DotChat) -> dict:
    path = STATE / HAND_SOCKET
    info = path.lstat()
    if not (
        stat.S_ISSOCK(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o600
    ):
        raise chrome.Fault("approved helper socket refused")
    window = attached_call("ensure_dot", {})
    if set(window) != {"pid", "window_id"}:
        raise chrome.Fault("verified Dot target refused")
    def open_reply(token):
        _socket_call("click", {**window, "element_token": token})

    return read_thread(dot_chat, window, attached_call, open_reply)


def surface_snapshot(dot_chat: chrome.DotChat, directory: int, output: dict) -> dict:
    stopped = False

    def stop(_signum, _frame):
        nonlocal stopped
        stopped = True

    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, stop)
    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
    chrome.require_absent(directory, HAND_SOCKET)
    with chrome.existing_directory(PROFILE) as profile:
        profile_info = os.fstat(profile)
        if profile_info.st_uid != os.geteuid() or profile_info.st_mode & 0o022:
            raise chrome.Fault("approved profile refused")
        with chrome.launch(CHROME, PROFILE, "about:blank", lambda: stopped) as pipe:
            hand = SurfaceHand(pipe, "app.slack.com", dot_chat)
            hand.start_from_landing()
            pipe.deadline = time.monotonic() + 24
            window = hand.ensure_dot()
            output["workspace_other_attested"] = True
            hand.start_document = None
            def open_reply(token):
                hand.call("click", {**window, "element_token": token})

            snapshot = read_thread(dot_chat, window, hand.call, open_reply)
        chrome.require_absent(profile, "SingletonLock")
    if stopped:
        raise chrome.Fault("proof interrupted")
    return snapshot


def main() -> int:
    result = {
        "workspace_other_attested": False,
        "dot_box_visible": False,
        "dot_reply_visible": False,
    }
    try:
        if sys.argv[1:] not in (["surface"], ["attached"]) or os.geteuid() == 0:
            raise chrome.Fault("proof invocation refused")
        mode = sys.argv[1]
        os.umask(0o077)
        with chrome.existing_directory(STATE) as directory:
            info = os.fstat(directory)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise chrome.Fault("private proof directory refused")
            workspace = private_file(directory, chrome.WORKSPACE_HANDOFF, 256)
            if not re.fullmatch(
                rb"https://app\.slack\.com/client/T[A-Z0-9]+\n", workspace
            ):
                raise chrome.Fault("workspace handoff refused")
            settings = json.loads(private_file(directory, SETTINGS_FILE, 2048))
            if set(settings) != {"sender_name", "dot_name", "lock_dir"}:
                raise chrome.Fault("proof settings refused")
            sender, dot = (settings[key] for key in ("sender_name", "dot_name"))
            lock = Path(settings["lock_dir"])
            if (
                lock.parent != STATE
                or not all(
                    isinstance(name, str) and name and name.isprintable()
                    for name in (sender, dot)
                )
                or sender == dot
            ):
                raise chrome.Fault("private proof settings refused")
            chat = chrome.DotChat(
                workspace.decode("ascii").rstrip("\n"), dot, STATE / "dot-chat.json"
            )
            with ExitStack() as locks:
                private_mask = os.umask(0o027)
                try:
                    held = locks.enter_context(dot_lock(lock))
                finally:
                    os.umask(private_mask)
                if held is None:
                    raise chrome.Fault("shared Dot lock busy")
                snapshot = (
                    surface_snapshot(chat, directory, result)
                    if mode == "surface"
                    else attached_snapshot(chat)
                )
                result.update(check_snapshot(snapshot, sender, dot))
        success = result["dot_box_visible"] and result["dot_reply_visible"]
    except chrome.SignIn:
        print("proof.sign_in_required=true", file=sys.stderr)
        return chrome.SIGN_IN_EXIT
    except (
        chrome.Fault,
        OSError,
        ValueError,
        AttributeError,
        KeyError,
        TypeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        success = False
    print(json.dumps(result, sort_keys=True))
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
