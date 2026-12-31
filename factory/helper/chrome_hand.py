#!/usr/bin/env python3
"""A private Chrome accessibility and input helper for slack_window.py."""

import argparse
import errno
import fcntl
import json
import math
import os
import re
import select
import signal
import socket
import stat
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import urljoin, urlsplit

from popcorn_settings import load_settings

TOOLS = {"list_windows", "get_window_state", "type_text", "click", "ensure_dot"}
ROLES = {
    "RootWebArea": "AXWebArea", "textbox": "AXTextArea", "list": "AXList",
    "listitem": "AXGroup", "button": "AXButton", "link": "AXLink",
    "StaticText": "AXStaticText", "toolbar": "AXToolbar", "heading": "AXHeading",
    "img": "AXImage", "image": "AXImage", "checkbox": "AXCheckBox",
}
LIST_WRAPPERS = {"generic", "group", "listitem", "paragraph", "none"}
FRAME_EVENTS = {"Page.frameNavigated", "Page.navigatedWithinDocument",
                "Page.frameStartedNavigating", "Page.frameDetached",
                "Target.detachedFromTarget", "Inspector.detached"}
MAX_ELEMENTS = 8000
MAX_PACKET = 32 * 1024 * 1024
CDP_WAIT = 3
CHROME_CLOSE_WAIT = 12
CHROME_TERM_WAIT = 2
SLACK = "https://app.slack.com"
WORKSPACE_PATH = re.compile(r"/client/(T[A-Z0-9]+)(?:/|$)")
AUTH_PATH = re.compile(r"(?:^|/)(?:signin|sign-in|sign_in|sso|checkcookie|login|"
                       r"auth|oauth|challenge|captcha|verify)(?:/|$)", re.IGNORECASE)
BOOTSTRAP_WAIT = 8
WORKSPACE_HANDOFF = "workspace-url"
BOOTSTRAP_REFUSED = "chrome_hand: workspace bootstrap refused"
CLIENT = re.compile(r"/client/(T[A-Z0-9]+)(?:/([A-Z][A-Z0-9]+))?/?")
SIDEBAR = ".p-channel_sidebar a[href]"
DM_ROWS = '.p-channel_sidebar [role="treeitem"][data-item-key^="D"]'
CHALLENGE = ("input[type=password], iframe[src*='captcha'], "
             "#challenge-form, [data-qa='sign_in_form']")
SIGN_IN = "Slack needs you to sign in again."
SIGN_IN_EXIT = 7


class Fault(Exception):
    pass


class SignIn(Fault):
    pass


class DocumentChanged(Fault):
    pass


class CommandFault(Fault):
    pass


def page_host(url: str) -> str | None:
    parsed = urlsplit(url)
    return parsed.hostname if parsed.scheme in ("https", "http") else None


def slack_route(url):
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.netloc == "app.slack.com":
        return CLIENT.fullmatch(parsed.path)
    return None


def dm_url(url, workspace):
    route = slack_route(url)
    if route and route[1] == workspace and (chat := route[2]) and chat.startswith("D"):
        return f"{SLACK}/client/{workspace}/{chat}"
    return None


def auth_page(tab):
    parsed = urlsplit(tab["url"])
    host = parsed.hostname or ""
    return (parsed.scheme == "https" and (host == "slack.com" or host.endswith(".slack.com"))
            and (parsed.path.split("/")[1:2] in (["signin"], ["sign-in"], ["sso"], ["checkcookie"])
                 or tab.get("title") in {"Sign in to Slack", "Sign in | Slack", "Just a moment...",
                                     "Verify you are human"}))


class DotChat:
    def __init__(self, launcher, dot_name, state):
        route = slack_route(launcher)
        if not route or route[2] or launcher.rstrip("/") != f"{SLACK}/client/{route[1]}":
            raise Fault("Chrome needs a private Slack workspace landing address")
        self.launcher = launcher
        self.name = dot_name
        self.workspace = route[1]
        self.title = re.compile(rf"{re.escape(dot_name)} \(DM\) - [^\r\n]+ - Slack")
        self.state = state

    def matches_title(self, title):
        return self.title.fullmatch(title.lstrip("! ")) is not None

    def latch_sign_in(self):
        data = self.read()
        if data.get("sign_in"):
            return False
        self.write({**data, "sign_in": True})
        return True

    def read(self):
        try:
            fd = os.open(self.state, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {}
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid() or info.st_size > 2048):
                raise Fault("Dot chat settings must be a private regular file")
            data = json.load(stream)
        if (not isinstance(data, dict) or set(data) - {"url", "sign_in"}
                or type(data.get("sign_in", False)) is not bool):
            raise Fault("invalid Dot chat settings")
        if "url" in data and (not isinstance(data["url"], str)
                              or dm_url(data["url"], self.workspace) != data["url"]):
            raise Fault("invalid saved Dot chat address")
        return data

    def write(self, data):
        with ExitStack() as cleanup:
            with tempfile.NamedTemporaryFile(dir=self.state.parent, prefix=".dot-chat-",
                                             delete=False, mode="w", encoding="utf-8") as stream:
                temporary = Path(stream.name)
                cleanup.callback(temporary.unlink, missing_ok=True)
                json.dump(data, stream)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.state)
            parent = os.open(self.state.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)


class Pipe:
    def __init__(self, pid: int, reader: int, writer: int, stopping):
        self.pid, self.reader, self.writer = pid, reader, writer
        self.stopping = stopping
        self.serial = self.revision = 0
        self.dead = self.broken = False
        self.deadline = 0
        self.pending = bytearray()
        os.set_blocking(reader, False)
        os.set_blocking(writer, False)

    def ended(self) -> bool:
        if not self.dead:
            self.dead = bool(os.waitpid(self.pid, os.WNOHANG)[0])
        return self.dead

    def wait_for_exit(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while not self.ended() and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.ended()

    def ready(self, fd: int, reading: bool, deadline: float) -> None:
        while not (self.stopping() or self.ended()):
            left = deadline - time.monotonic()
            if left <= 0:
                raise Fault("Chrome did not answer")
            r, w, _ = select.select([fd] if reading else [], [] if reading else [fd],
                                    [], min(left, 0.2))
            if r or w:
                return
        raise Fault("Chrome stopped")

    def read(self, deadline: float) -> dict[str, object]:
        while (end := self.pending.find(0)) < 0:
            self.ready(self.reader, True, deadline)
            chunk = os.read(self.reader, 65536)
            if not chunk or len(self.pending) + len(chunk) > MAX_PACKET:
                self.broken = True
                raise Fault("Chrome pipe closed or exceeded its limit")
            self.pending.extend(chunk)
        packet = json.loads(self.pending[:end])
        del self.pending[:end + 1]
        return packet

    def exchange(self, commands, session=None) -> list[dict[str, object]]:
        deadline = min(self.deadline, time.monotonic() + CDP_WAIT)
        records = []
        for method, params in commands:
            self.serial += 1
            record = {"id": self.serial, "method": method, "params": params}
            if session is not None:
                record["sessionId"] = session
            records.append(record)
        data = b"".join(json.dumps(record).encode() + b"\0" for record in records)
        offset = 0
        try:
            while offset < len(data):
                self.ready(self.writer, False, deadline)
                offset += os.write(self.writer, data[offset:])
        except (OSError, Fault):
            self.broken = True
            raise

        waiting = {record["id"] for record in records}
        replies = {}
        while waiting:
            packet = self.read(deadline)
            if packet.get("method") in FRAME_EVENTS:
                self.revision += 1
            reply_id = packet.get("id")
            if reply_id in waiting and packet.get("sessionId") == session:
                if not isinstance(packet.get("result"), dict):
                    raise CommandFault("Chrome refused a command")
                waiting.remove(reply_id)
                replies[reply_id] = packet["result"]
        return [replies[record["id"]] for record in records]


@contextmanager
def launch(chrome: str, profile: Path, url: str, stopping):
    with ExitStack() as parent, ExitStack() as child:
        chrome_read, writer = os.pipe()
        child.callback(os.close, chrome_read)
        parent.callback(os.close, writer)
        reader, chrome_write = os.pipe()
        parent.callback(os.close, reader)
        child.callback(os.close, chrome_write)

        # Reserve copies above 4 before mapping Chrome's pipe ends onto 3 and 4.
        keep = []
        for fd in (chrome_read, chrome_write):
            duplicate = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 5)
            child.callback(os.close, duplicate)
            keep.append(duplicate)
        actions = [(os.POSIX_SPAWN_DUP2, fd, target)
                   for fd, target in zip(keep, (3, 4))]
        actions.extend((os.POSIX_SPAWN_OPEN, fd, os.devnull, mode, 0)
                       for fd, mode in ((0, os.O_RDONLY), (1, os.O_WRONLY),
                                        (2, os.O_WRONLY)))
        argv = [chrome, f"--user-data-dir={profile}", "--remote-debugging-pipe",
                "--no-first-run", "--no-default-browser-check", url]
        with checked_launch_profile(profile):
            pid = os.posix_spawnp(chrome, argv, os.environ, file_actions=actions)
        child.close()
        pipe = Pipe(pid, reader, writer, stopping)
        try:
            yield pipe
        finally:
            parent.close()
            # Pipe EOF asks Chrome to quit normally before any signal is sent.
            if not pipe.wait_for_exit(CHROME_CLOSE_WAIT):
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass  # Chrome exited between the wait and the signal.
                if not pipe.wait_for_exit(CHROME_TERM_WAIT):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass  # Reap it below even if it just exited.
                    os.waitpid(pid, 0)
                    pipe.dead = True


@contextmanager
def existing_directory(path: Path):
    if path.anchor != "/" or ".." in path.parts:
        raise Fault("bootstrap needs an absolute directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for name in path.parts[1:]:
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def singleton_state(directory):
    name = "SingletonLock"
    try:
        before = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISLNK(before.st_mode) or before.st_uid != os.geteuid():
        raise Fault("Chrome profile singleton refused")
    target = os.readlink(name, dir_fd=directory)
    hostname = socket.gethostname()
    match = re.fullmatch(re.escape(hostname) + r"-([1-9][0-9]{0,6})", target)
    if not hostname or not match or not 1 < (pid := int(match[1])) < 4194304:
        raise Fault("Chrome profile singleton refused")
    try:
        process = os.pidfd_open(pid)
    except OSError as exc:
        if exc.errno != errno.ESRCH:
            raise Fault("Chrome profile process state uncertain") from None
    except AttributeError:
        raise Fault("Chrome profile process state uncertain") from None
    else:
        os.close(process)
        raise Fault("Chrome profile process still exists")
    after = os.stat(name, dir_fd=directory, follow_symlinks=False)
    identity = before.st_dev, before.st_ino, before.st_ctime_ns
    if (after.st_dev, after.st_ino, after.st_ctime_ns) != identity:
        raise Fault("Chrome profile singleton changed")
    # Chromium owns the singleton and performs the exclusive takeover itself.
    return identity, target


@contextmanager
def checked_launch_profile(profile):
    with existing_directory(profile) as directory:
        before = os.fstat(directory)
        if before.st_uid != os.geteuid() or before.st_mode & 0o022:
            raise Fault("unsafe Chrome profile directory")
        singleton = singleton_state(directory)
        with existing_directory(profile) as current:
            after = os.fstat(current)
            if (before.st_dev, before.st_ino, before.st_uid, before.st_mode) != (
                after.st_dev, after.st_ino, after.st_uid, after.st_mode
            ) or singleton_state(current) != singleton:
                raise Fault("Chrome profile changed before launch")
            yield


def find_workspace(pipe):
    seen = set()
    previous = set()
    while time.monotonic() < pipe.deadline:
        reply, = pipe.exchange([("Target.getTargets", {})])
        workspaces = set()
        for target in reply["targetInfos"]:
            if target["type"] != "page":
                continue
            url = target["url"]
            if not url.isprintable() or " " in url:
                continue
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            if host == "slack.com" or host.endswith(".slack.com"):
                if AUTH_PATH.search(parsed.path) or AUTH_PATH.search(parsed.fragment):
                    raise Fault("Slack sign-in route")
            if url.startswith(SLACK + "/") and (route := WORKSPACE_PATH.match(parsed.path)):
                workspaces.add(route[1])
        seen.update(workspaces)
        if len(seen) > 1:
            raise Fault("Slack workspace is ambiguous")
        if workspaces and workspaces == previous:
            return f"{SLACK}/client/{next(iter(workspaces))}"
        previous = workspaces
        time.sleep(0.2)
    raise Fault("Slack workspace did not become ready")


def require_absent(dir_fd, name):
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise Fault("bootstrap path already exists")


def write_workspace(dir_fd, workspace):
    staging = ".workspace-" + token_urlsafe(12)
    fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write(workspace + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(staging, WORKSPACE_HANDOFF, src_dir_fd=dir_fd, dst_dir_fd=dir_fd,
                follow_symlinks=False)
    finally:
        os.unlink(staging, dir_fd=dir_fd)
    os.fsync(dir_fd)


def bootstrap_workspace(options) -> int:
    if os.environ.get("POPCORN_SLACK_WORKSPACE_URL"):
        raise Fault("workspace already configured")
    uid = os.geteuid()
    profile = options.profile.expanduser()
    stopped = False

    def stop(_signum, _frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    os.umask(0o077)
    with existing_directory(options.state_dir.expanduser()) as fd:
        info = os.fstat(fd)
        if info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
            raise Fault("unsafe bootstrap state directory")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require_absent(fd, WORKSPACE_HANDOFF)
        with launch(options.chrome, profile, SLACK + "/client", lambda: stopped) as pipe:
            pipe.deadline = time.monotonic() + BOOTSTRAP_WAIT
            workspace = find_workspace(pipe)
        if stopped:
            raise Fault("workspace bootstrap interrupted")
        with existing_directory(profile) as profile_fd:
            require_absent(profile_fd, "SingletonLock")
        write_workspace(fd, workspace)
    print("chrome_hand: workspace handoff created")
    return 0


def ax_value(node: dict[str, object], field: str):
    return node.get(field, {}).get("value")


def attributes(node: dict) -> dict[str, str]:
    attrs = node.get("attributes", [])
    return dict(zip(attrs[::2], attrs[1::2]))


def descendants(node: dict):
    yield node
    for child in node.get("children", []):
        yield from descendants(child)


def tree_dm(row: dict, dot: DotChat) -> str | None:
    attrs = attributes(row)
    key = attrs.get("data-item-key", "")
    if attrs.get("role") != "treeitem" or not re.fullmatch(r"D[A-Z0-9]+", key):
        return None
    entries = [n for n in descendants(row)
               if attributes(n).get("data-qa") == "channel-sidebar-channel"]
    if (len(entries) != 1 or
            attributes(entries[0]).get("data-qa-channel-sidebar-channel-id") != key):
        return None
    nodes = list(descendants(entries[0]))
    if not any(attributes(n).get("data-qa") == "channel-prefix-im-avatar"
               for n in nodes):
        return None
    names = [n for n in nodes
             if "p-channel_sidebar__name" in attributes(n).get("class", "").split()]
    if len(names) != 1:
        return None
    text = "".join(n["nodeValue"] for n in descendants(names[0])
                   if n.get("nodeType") == 3)
    if text != dot.name:
        return None
    return dm_url(f"{dot.launcher.rstrip('/')}/{key}", dot.workspace)


def properties(node: dict[str, object]) -> dict[str, object]:
    parsed = {}
    for prop in node.get("properties", []):
        name, value = prop["name"], prop["value"]
        if name in ("disabled", "readonly", "focused") or "value" in value:
            parsed[name] = value["value"]
    return parsed


def ax_walk(nodes, root, frame, in_list=False):
    """Yield AX nodes with list-item layout wrappers transparent to Slack's reader."""
    todo = [(root, None, 0, in_list)]
    seen = set()
    while todo:
        key, parent, depth, in_list = todo.pop()
        if key in seen or key not in nodes:
            continue
        seen.add(key)
        node = nodes[key]
        role = ax_value(node, "role")
        if node.get("frameId", frame) != frame or role in {"iframe", "Iframe"}:
            continue
        if not node["ignored"] and not (in_list and role in LIST_WRAPPERS):
            yield node, parent, depth
            parent, depth = key, depth + 1
        in_list = role == "list" or (in_list and role in LIST_WRAPPERS)
        todo.extend((child, parent, depth, in_list)
                    for child in reversed(node.get("childIds", [])))


class Hand:
    def __init__(self, pipe: Pipe, host: str, dot=None):
        self.pipe, self.host, self.dot = pipe, host, dot
        self.target = self.session = self.view = self.verified = None

    def cdp(self, method: str, page: bool = True, **params):
        return self.pipe.exchange([(method, params)], self.session if page else None)[0]

    def tabs(self):
        return [tab for tab in self.cdp("Target.getTargets", False)["targetInfos"]
                if tab["type"] == "page"]

    def windows(self) -> list[dict[str, object]]:
        return [{"pid": self.pipe.pid, "window_id": tab["targetId"],
                 "app_name": "Slack", "title": tab["title"]}
                for tab in self.tabs() if page_host(tab["url"]) == self.host]

    def document(self) -> tuple[str, str, str, int]:
        frame = self.cdp("Page.getFrameTree")["frameTree"]["frame"]
        if self.dot is not None and auth_page(frame):
            raise SignIn()
        if page_host(frame["url"]) != self.host or not frame.get("loaderId"):
            raise Fault("page is outside the configured host or has no document")
        return frame["id"], frame["loaderId"], frame["url"], self.pipe.revision

    def same_document(self, document) -> None:
        if self.document() != document:
            raise DocumentChanged("snapshot page changed")

    def target_info(self):
        return self.cdp("Target.getTargetInfo", False, targetId=self.target)["targetInfo"]

    def page_title(self) -> str:
        tab = self.target_info()
        if self.dot is not None and auth_page(tab):
            raise SignIn()
        if page_host(tab["url"]) != self.host:
            raise Fault("page left the configured host")
        return tab["title"]

    def attach(self, target, tabs):
        if target == self.target:
            return
        if self.session is not None and any(tab["targetId"] == self.target for tab in tabs):
            self.cdp("Target.detachFromTarget", False, sessionId=self.session)
        self.view = self.target = self.session = None
        attached = self.cdp("Target.attachToTarget", False, targetId=target, flatten=True)
        self.session = attached["sessionId"]
        self.cdp("Page.enable")
        self.target = target

    def checked_root(self, tab):
        if auth_page(tab):
            raise SignIn()
        url = tab["url"]
        route = slack_route(url)
        if not (route and route[1] == self.dot.workspace) and url.rstrip("/") != SLACK + "/client":
            raise Fault("page is outside the configured Slack workspace")
        document = self.document()
        if document[2] != url:
            raise DocumentChanged("Slack page changed")
        root = self.cdp("DOM.getDocument", depth=0)["root"]["nodeId"]
        if self.cdp("DOM.querySelector", nodeId=root, selector=CHALLENGE)["nodeId"]:
            raise SignIn()
        self.same_document(document)
        return document, root

    def initial_root(self, tab: dict) -> tuple:
        until = time.monotonic() + 5
        while time.monotonic() < until:
            if auth_page(tab):
                raise SignIn()
            frame = self.cdp("Page.getFrameTree")["frameTree"]["frame"]
            if auth_page(frame):
                raise SignIn()
            if frame.get("url") not in ("", "about:blank"):
                try:
                    return self.checked_root(tab)
                except DocumentChanged:
                    if tab["url"].rstrip("/") != self.dot.launcher.rstrip("/"):
                        raise
            time.sleep(0.1)
            tab = self.target_info()
        raise Fault("Slack startup did not settle")

    def link_url(self, node, base):
        attrs = attributes(node)
        if attrs.get("role") == "treeitem":
            return tree_dm(node, self.dot)
        href = attrs.get("href")
        if href:
            absolute = urljoin(base, href)
            if dm_url(absolute, self.dot.workspace) == absolute:
                return absolute
        return None

    def sidebar_ids(self, root):
        return self.cdp("DOM.querySelectorAll", nodeId=root, selector=SIDEBAR)["nodeIds"]

    def sidebar_dm(self, document, root):
        hits = []
        for node in self.sidebar_ids(root):
            dom = self.cdp("DOM.describeNode", nodeId=node)["node"]
            url = self.link_url(dom, document[2])
            if url is None:
                continue
            backend = dom["backendNodeId"]
            partial = self.cdp("Accessibility.getPartialAXTree", backendNodeId=backend,
                               fetchRelatives=False)["nodes"]
            for item in partial:
                if (item.get("backendDOMNodeId") == backend and not item["ignored"]
                        and ax_value(item, "role") == "link"
                        and ax_value(item, "name") == self.dot.name):
                    hits.append((node, backend, url))
        if self.cdp("DOM.querySelector", nodeId=root, selector=DM_ROWS)["nodeId"]:
            rows = self.cdp("DOM.querySelectorAll", nodeId=root, selector=DM_ROWS)
            for node in rows["nodeIds"]:
                dom = self.cdp("DOM.describeNode", nodeId=node, depth=-1)["node"]
                url = tree_dm(dom, self.dot)
                if url is not None:
                    hits.append((node, dom["backendNodeId"], url))
        self.same_document(document)
        if len(hits) > 1:
            raise Fault("Slack sidebar shows more than one matching direct message")
        return hits[0] if hits else None

    def ready_sidebar(self, document, root):
        until = time.monotonic() + 8
        while True:
            try:
                found = self.sidebar_dm(document, root)
            except DocumentChanged:
                found = None
            if found is not None:
                return document, found
            if time.monotonic() >= until:
                raise Fault("Slack sidebar does not show the matching direct message")
            time.sleep(0.15)
            document, root = self.initial_root(self.target_info())

    def wait_for_dm(self, url):
        until = time.monotonic() + 8
        while time.monotonic() < until:
            tab = self.target_info()
            if auth_page(tab):
                raise SignIn()
            if tab["url"] == "":
                time.sleep(0.1)
                continue
            if dm_url(tab["url"], self.dot.workspace) == url:
                try:
                    self.checked_root(tab)
                except DocumentChanged:
                    pass
                else:
                    if self.dot.matches_title(tab["title"]):
                        return
            route = slack_route(tab["url"])
            if (route and route[1] != self.dot.workspace) or page_host(tab["url"]) != self.host:
                break
            time.sleep(0.1)
        raise Fault("Slack did not show the verified Dot chat")

    def ensure_dot(self):
        self.view = self.verified = None
        data = self.dot.read()
        saved = data.get("url")
        tabs = self.tabs()
        workspace_tabs = [tab for tab in tabs if (route := slack_route(tab["url"]))
                          and route[1] == self.dot.workspace]
        home_tabs = [tab for tab in tabs if tab["url"] in (SLACK + "/client", SLACK + "/client/")]
        candidates = [*workspace_tabs, *(home_tabs if saved else [])]
        if candidates:
            tab = max(candidates, key=lambda item: (
                saved is not None and dm_url(item["url"], self.dot.workspace) == saved
                and self.dot.matches_title(item["title"]),
                item["targetId"] == self.target,
                bool(slack_route(item["url"])),
            ))
            self.attach(tab["targetId"], tabs)
        else:
            if any(auth_page(tab) for tab in tabs):
                raise SignIn()
            target = self.cdp("Target.createTarget", False, url=saved or self.dot.launcher)["targetId"]
            self.attach(target, tabs)
        tab = self.target_info()
        if tab["url"] == "about:blank":
            # A newly created tab can be reported before its first document commits.
            until = time.monotonic() + 4
            while tab["url"] == "about:blank" and time.monotonic() < until:
                time.sleep(0.1)
                tab = self.target_info()
        document, root = self.initial_root(tab)
        if saved:
            url = saved
            if dm_url(document[2], self.dot.workspace) != url:
                if self.cdp("Page.navigate", url=url).get("errorText"):
                    raise Fault("Slack navigation failed")
        else:
            route = slack_route(document[2])
            if not route or route[1] != self.dot.workspace:
                raise Fault("Slack did not open the configured workspace")
            document, (_, backend, url) = self.ready_sidebar(document, root)
            current, root = self.checked_root(self.target_info())
            if current != document:
                raise Fault("Slack sidebar document changed")
            if dm_url(document[2], self.dot.workspace) != url:
                selection = self.sidebar_dm(document, root)
                if selection is None or selection[1:] != (backend, url):
                    raise Fault("Slack sidebar entry changed")
                node = selection[0]
                dom = self.cdp("DOM.describeNode", nodeId=node, depth=-1)["node"]
                if (dom["backendNodeId"] != backend or self.link_url(dom, document[2]) != url):
                    raise Fault("Slack sidebar entry changed")
                self.same_document(document)
                self.cdp("DOM.scrollIntoViewIfNeeded", backendNodeId=backend)
                owners, descendants = set(), [dom]
                while descendants:
                    child = descendants.pop()
                    owners.add(child["backendNodeId"])
                    descendants.extend(child.get("children", []))
                self.click(backend, owners, document)
        self.wait_for_dm(url)
        if data != {"url": url}:
            self.dot.write({"url": url})
        self.verified = self.target, url
        return {"pid": self.pipe.pid, "window_id": self.target}

    def verify_dot(self, target):
        if self.dot is None:
            return None
        if target != self.target:
            raise Fault("unknown Dot window")
        tab = self.target_info()
        if auth_page(tab):
            raise SignIn()
        url = dm_url(tab["url"], self.dot.workspace)
        if self.verified != (target, url):
            if url is not None and url == self.dot.read().get("url"):
                self.checked_root(tab)  # A blocked ensure may have dropped verification during a challenge.
            raise Fault("the verified Dot chat changed")
        document, _ = self.checked_root(tab)
        if not self.dot.matches_title(tab["title"]):
            raise Fault("the verified Dot chat changed")
        return document

    def quads(self, backend: int) -> list[list[float]]:
        try:
            result = self.cdp("DOM.getContentQuads", backendNodeId=backend)
        except CommandFault:
            return []  # An AX node can exist without a rendered box.
        return [quad for quad in result.get("quads", []) if len(quad) == 8
                and all(math.isfinite(n) for n in quad)]

    def snapshot(self, limit: int, verified=None) -> dict[str, object]:
        self.view = None
        document = verified or self.document()
        self.same_document(document)
        title = self.page_title()
        if self.dot is not None and not self.dot.matches_title(title):
            raise Fault("page title changed")
        frame = document[0]
        tree = self.cdp("Accessibility.getFullAXTree", frameId=frame)["nodes"]
        nodes = {node["nodeId"]: node for node in tree}
        root, = [key for key, node in nodes.items()
                 if ax_value(node, "role") == "RootWebArea"
                 and node.get("frameId", frame) == frame]
        elements, tokens, indexes, lines = [], {}, {}, []
        for node, parent, depth in ax_walk(nodes, root, frame):
            key = node["nodeId"]
            role = ROLES.get(ax_value(node, "role"), "AXGroup")
            label, value = ax_value(node, "name"), ax_value(node, "value")
            props = properties(node)
            enabled = not (props.get("disabled") or props.get("readonly"))
            backend = node.get("backendDOMNodeId")
            box = None
            if backend and role in {"AXTextArea", "AXButton"}:
                points = [n for quad in self.quads(backend) for n in quad]
                if points:
                    xs, ys = points[::2], points[1::2]
                    box = {"x": min(xs), "y": min(ys), "w": max(xs) - min(xs),
                           "h": max(ys) - min(ys)}
            if role == "AXTextArea" and not value:
                value = "".join(ax_value(desc, "name") or ""
                                for desc, _, _ in ax_walk(nodes, key, frame)
                                if ax_value(desc, "role") == "StaticText")
            index = indexes[key] = len(elements)
            token = token_urlsafe(18)
            elements.append({"element_index": index, "element_token": token,
                             "parent_index": indexes.get(parent), "depth": depth,
                             "order": index, "frame": box, "enabled": enabled,
                             "value": value, "label": label, "role": role})
            if enabled and backend:
                tokens[token] = (backend, role, key)
            line = f'{"  " * depth}- {role}'
            if label is not None:
                line += " " + json.dumps(label, ensure_ascii=False)
            if value is not None:
                line += " = " + json.dumps(value, ensure_ascii=False)
            lines.append(line)
            if len(elements) == limit:
                break
        self.same_document(document)
        self.view = (document, title, nodes, tokens)
        return {"window_title": title, "elements": elements,
                "tree_markdown": "\n".join(lines)}

    def type_text(self, backend: int, text: str, document) -> None:
        self.cdp("DOM.focus", backendNodeId=backend)
        for key in text:
            nodes = self.cdp("Accessibility.getPartialAXTree", backendNodeId=backend,
                             fetchRelatives=False)["nodes"]
            if not any(node.get("backendDOMNodeId") == backend
                       and properties(node).get("focused") for node in nodes):
                raise Fault("textbox lost focus")
            self.same_document(document)
            self.pipe.exchange([
                ("Input.dispatchKeyEvent", {"type": "keyDown", "key": key, "text": key}),
                ("Input.dispatchKeyEvent", {"type": "keyUp", "key": key}),
            ], self.session)

    def click(self, backend: int, owners, document) -> None:
        quads = self.quads(backend)
        if not quads:
            raise Fault("element has no clickable box")
        quad = quads[0]
        x, y = (sum(quad[axis::2]) / 4 for axis in (0, 1))
        hit = self.cdp("DOM.getNodeForLocation", x=int(x), y=int(y))
        target = hit.get("backendNodeId")
        if hit.get("frameId") != document[0] or not target:
            raise Fault("the element does not own its click point")
        if target not in owners:
            node = self.cdp("DOM.describeNode", backendNodeId=backend, depth=-1)["node"]
            if node["backendNodeId"] != backend or not any(
                child.get("backendNodeId") == target for child in descendants(node)
            ):
                raise Fault("the element does not own its click point")
        self.same_document(document)
        mouse = {"x": x, "y": y, "button": "left", "clickCount": 1}
        # Queue one press and release together. An uncertain receipt never causes a retry.
        self.pipe.exchange([
            ("Input.dispatchMouseEvent", dict(mouse, type="mousePressed", buttons=1)),
            ("Input.dispatchMouseEvent", dict(mouse, type="mouseReleased", buttons=0)),
        ], self.session)

    def call(self, tool: str, args: dict[str, object]) -> dict[str, object]:
        if not isinstance(tool, str) or tool not in TOOLS or not isinstance(args, dict):
            raise Fault("unsupported helper request")
        self.pipe.deadline = time.monotonic() + (80 if tool == "type_text" else 24)
        if tool == "list_windows":
            return {"windows": self.windows()}
        if tool == "ensure_dot":
            if args or self.dot is None:
                raise Fault("unsupported Dot chat request")
            return self.ensure_dot()
        target = args.get("window_id")
        if args.get("pid") != self.pipe.pid or not isinstance(target, str):
            raise Fault("unknown window")
        if tool == "get_window_state":
            limit = args.get("max_elements", MAX_ELEMENTS)
            if type(limit) is not int or not 0 < limit <= MAX_ELEMENTS:
                raise Fault("invalid max_elements")
            if self.dot is None:
                tabs = self.tabs()
                if not any(tab["targetId"] == target and page_host(tab["url"]) == self.host for tab in tabs):
                    raise Fault("unknown window")
                self.attach(target, tabs)
            return self.snapshot(limit, self.verify_dot(target))

        self.verify_dot(target)
        token = args.get("element_token")
        if not self.view or target != self.target or not isinstance(token, str):
            raise Fault("unknown snapshot token")
        document, title, nodes, tokens = self.view
        if token not in tokens:
            raise Fault("unknown snapshot token")
        self.view = None
        backend, role, key = tokens[token]
        current_title = self.page_title()
        if self.dot is not None:
            current_title, title = current_title.lstrip("! "), title.lstrip("! ")
        if current_title != title:
            raise Fault("page title changed")
        self.same_document(document)
        if tool == "type_text":
            value = args.get("text")
            if (role != "AXTextArea" or not isinstance(value, str) or
                    (value and not value.isprintable())):
                raise Fault("type_text needs a textbox and printable text")
            self.type_text(backend, value, document)
        else:
            self.click(backend, {backend}, document)
        return {}


def receive(conn: socket.socket) -> dict[str, object]:
    with conn.makefile("rb") as stream:
        line = stream.readline(MAX_PACKET + 1)
    if not line.endswith(b"\n") or len(line) > MAX_PACKET:
        raise Fault("incomplete socket message")
    packet = json.loads(line)
    if not isinstance(packet, dict):
        raise Fault("invalid socket message")
    return packet


def send(conn: socket.socket, packet: dict[str, object]) -> None:
    conn.sendall(json.dumps(packet).encode() + b"\n")


@contextmanager
def listener(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise Fault("socket directory must be owned by this user with mode 0700")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            previous = path.lstat()
        except FileNotFoundError:
            previous = None
        if previous is not None:
            if not stat.S_ISSOCK(previous.st_mode) or previous.st_uid != info.st_uid:
                raise Fault("socket path is already in use")
            path.unlink()
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path))
            try:
                path.chmod(0o600)
                server.listen()
                server.settimeout(0.2)
                yield server
            finally:
                path.unlink(missing_ok=True)
    finally:
        os.close(fd)


def serve(options: argparse.Namespace) -> int:
    host = page_host(options.url)
    if host is None:
        raise Fault("serve needs an HTTP or HTTPS URL")
    stopped = False

    def stop(_signum, _frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    os.umask(0o077)
    path = options.socket.expanduser()
    dot = None
    if options.settings is not None:
        _, settings = load_settings(options.settings)
        dot = DotChat(options.url, settings["dot_name"], path.with_name("dot-chat.json"))
    with listener(path) as server, launch(
            options.chrome, options.profile.expanduser(), options.url,
            lambda: stopped) as pipe:
        hand = Hand(pipe, host, dot)
        while not (stopped or pipe.ended() or pipe.broken):
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            with conn:
                if stopped:
                    break
                conn.settimeout(2)
                try:
                    request = receive(conn)
                    if stopped:
                        break
                    response = {"result": hand.call(request["tool"], request["args"])}
                except SignIn:
                    hand.view = None
                    try:
                        notice = dot is not None and dot.latch_sign_in()
                    except (Fault, OSError, ValueError, RecursionError):
                        notice = False
                    response = {"sign_in": notice}
                except Fault as exc:
                    response = {"error": str(exc)}
                except (OSError, ValueError, KeyError, TypeError, RecursionError):
                    response = {"error": "Chrome helper request failed"}
                try:
                    send(conn, response)
                except OSError:
                    pass  # The caller went away. Input is never retried.
    return 0 if stopped else 1


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        if sys.argv[1:2] == ["bootstrap-workspace"]:
            self.exit(2, BOOTSTRAP_REFUSED + "\n")
        super().error(message)


def main() -> int:
    parser = Arguments(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    server = sub.add_parser("serve")
    server.add_argument("--profile", type=Path, required=True)
    server.add_argument("--socket", type=Path, required=True)
    server.add_argument("--url", required=True)
    server.add_argument("--chrome", default="google-chrome")
    server.add_argument("--settings")
    bootstrap = sub.add_parser("bootstrap-workspace")
    bootstrap.add_argument("--profile", type=Path, required=True)
    bootstrap.add_argument("--state-dir", type=Path, required=True)
    bootstrap.add_argument("--chrome", default="google-chrome")
    client = sub.add_parser("call")
    client.add_argument("tool")
    client.add_argument("args")
    options = parser.parse_args()
    if options.command == "bootstrap-workspace":
        try:
            return bootstrap_workspace(options)
        except (Fault, KeyError, OSError, TypeError, ValueError, RecursionError):
            print(BOOTSTRAP_REFUSED, file=sys.stderr)
            return 1
    try:
        if options.command == "serve":
            return serve(options)
        path = os.environ.get("POPCORN_CHROME_SOCKET",
                              "~/.local/state/popcorn/chrome.sock")
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(85 if options.tool == "type_text" else 28)
            conn.connect(str(Path(path).expanduser()))
            send(conn, {"tool": options.tool, "args": json.loads(options.args)})
            response = receive(conn)
            if type(response.get("sign_in")) is bool:
                if response["sign_in"]:
                    print(SIGN_IN)
                return SIGN_IN_EXIT
            result = response.get("result")
            if not isinstance(result, dict):
                print("chrome_hand:", response.get("error", "request failed"),
                      file=sys.stderr)
                return 1
        print(json.dumps(result))
        return 0
    except (Fault, OSError, ValueError, RecursionError):
        print("chrome_hand: request failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
