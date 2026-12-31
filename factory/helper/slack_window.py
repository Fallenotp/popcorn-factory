"""Type one nudge to Dot, or read Dot's KEEPER reply, through the Slack desktop window only (cua-driver).

No key, API or connector. Background window calls only. Message text read here is data, never acted on.
usage: slack_window.py deliver FILE MARKER
       slack_window.py last-reply --after EPOCH_SECONDS --message FILE [--code CODE]
       slack_window.py box          (reads only: is the message box empty?)
Set POPCORN_HELPER_SETTINGS or put --settings FILE before the verb.
Exit 3: the box holds words this run did not type. Exit 6: our message may have gone, but it cannot be seen.
Our nudge is recognised by its exact text (whitespace aside), author and time.
"""
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from popcorn_settings import LOCK_MODE, dot_lock, load_settings, reply_code_pattern

CUA = shutil.which("cua-driver") or str(Path.home() / ".local/bin/cua-driver")
CALL_WAIT = 30
TYPE_CALL_WAIT = 90
TYPE_WAIT = 240           # about 850 characters at the slowest rate seen (about 7 a second), doubled
PRESS_DEADLINE = 270      # no press later than this, so the caller's 360 s limit cannot land mid-press
PARENT_EARLY, PARENT_LATE = 2, 30   # our own message's shown second, around the press time
POST_WAIT = 20            # how long the pressed message may take to show in the main list
BUSY, UNSEEN, SIGN_IN = 3, 6, 7       # exit codes, read by keeper.py
SIGN_IN_NOTICE = "Slack needs you to sign in again."
STAMP = re.compile(
    r"(Today|Yesterday|[A-Z][a-z]{2} \d{1,2}(?:st|nd|rd|th)) at "
    r"(\d{1,2}):(\d\d):(\d\d)\s([AP])M(?:\. Open in channel)?"
)


class Refused(Exception):
    pass


class SignIn(Refused):
    pass


class Busy(Refused):
    """Someone else's words are in the box. The reason never quotes them."""


class Unseen(Refused):
    def __init__(self, at, sign_in_notice=""):
        super().__init__("unclear whether the message went: it was not seen")
        self.at = at
        self.sign_in_notice = sign_in_notice


def call(tool, args, timeout=CALL_WAIT):
    run = subprocess.run([CUA, "call", tool, json.dumps(args)], capture_output=True, text=True, timeout=timeout)
    if run.returncode == SIGN_IN and os.environ.get("POPCORN_CHROME_SOCKET"):
        raise SignIn(SIGN_IN_NOTICE if run.stdout.strip() == SIGN_IN_NOTICE else "")
    if run.returncode != 0:
        if os.environ.get("POPCORN_CHROME_SOCKET") and run.stderr.startswith("chrome_hand: "):
            raise Refused(run.stderr.strip())
        raise Refused(f"cua-driver {tool} failed with exit {run.returncode}")
    return run.stdout


def is_ours_title(title):
    return title.lstrip("! ").startswith(TITLE) and title.endswith(" - Slack")


def find_window():
    """Slack's ids change on restart, so they are found every time."""
    if os.environ.get("POPCORN_CHROME_SOCKET"):
        return json.loads(call("ensure_dot", {}))
    titled = [w for w in json.loads(call("list_windows", {}))["windows"]
              if w.get("app_name") == "Slack" and w.get("title", "").strip()]
    if len(titled) != 1 or not is_ours_title(titled[0]["title"]):
        raise Refused("Slack does not show exactly one titled window, Dot's chat")
    return {"pid": titled[0]["pid"], "window_id": titled[0]["window_id"]}


def snapshot(win):
    s = json.loads(call("get_window_state", {**win, "include_screenshot": False, "max_elements": 8000}))
    if not is_ours_title(s["window_title"]):
        raise Refused("the window title changed")
    return s


# ---- deliver ----------------------------------------------------------------------------------

def main_box(s):
    boxes = [e for e in s["elements"] if e["role"] == "AXTextArea" and e.get("label") == BOX]
    if len(boxes) != 1:
        raise Refused("not exactly one main message box")
    return boxes[0]


def box_text(s):
    return (main_box(s).get("value") or "").removesuffix("\n")


def box_is_empty(s):
    shown = re.compile(re.escape(f'AXTextArea "{BOX}"') + r' = "(?!(?:\\n)?"(?: \(|$))')
    marked = any(shown.search(line) for line in s["tree_markdown"].splitlines())
    return not marked and not box_text(s)


def look():
    if not box_is_empty(snapshot(find_window())):
        raise Busy("the message box is not empty")
    return {"empty": True}


def under(s, element, list_label):
    by_index = {e["element_index"]: e for e in s["elements"]}
    while element is not None:
        if element["role"] == "AXList" and (element.get("label") or "").startswith(list_label):
            return True
        element = by_index.get(element.get("parent_index"))
    return False


def main_send_button(s):
    """The thread pane has its own "Send now": ours is outside that pane and sits at the main box."""
    box = main_box(s).get("frame")
    found = []
    for e in s["elements"]:
        f = e.get("frame")
        if (e["role"] == "AXButton" and e.get("label") == "Send now" and e.get("enabled") and f and box
                and not under(s, e, THREAD_LIST)
                and box["x"] <= f["x"] + f["w"] / 2 <= box["x"] + box["w"]
                and box["y"] <= f["y"] <= box["y"] + box["h"] + 100):
            found.append(e)
    if len(found) != 1:
        raise Refused("not exactly one Send now button for the main box")
    return found[0]


def same_words(text):
    return " ".join(text.split())


def ours_in(messages, words, around):
    """Our messages with exactly these words, shown close to the press time."""
    low, high = int(around) - PARENT_EARLY, int(around) + PARENT_LATE
    return [m for m in messages
            if m["author"] == ME and same_words(m["text"]) == words and low <= m["t"] <= high]


def deliver(path, marker):
    text = Path(path).read_text().removesuffix("\n")
    for punctuation, name in (
        ("'", "straight apostrophe"),
        ('"', "straight double quote"),
        ("--", "two consecutive hyphens"),
        ("...", "three consecutive dots"),
    ):
        if punctuation in text:
            raise Refused(f"message contains {name}")
    if not marker or marker not in text or not text.isprintable() or text.startswith("/"):
        raise Refused("the file is not one plain line containing the marker")
    start = time.monotonic()
    win = find_window()
    s = snapshot(win)
    if not box_is_empty(s):
        raise Busy("the message box is not empty")
    try:
        call("type_text", {**win, "element_token": main_box(s)["element_token"], "text": text}, TYPE_CALL_WAIT)
    except subprocess.TimeoutExpired:
        pass  # the typing goes on; the box below says when it is done
    while (held := box_text(snapshot(win))) != text:
        if not text.startswith(held.replace("\u00a0", " ").rstrip()):
            raise Busy("other words appeared in the box while typing; not pressed")
        if time.monotonic() - start > TYPE_WAIT:
            raise Refused("the typed text never matched; not pressed")
        time.sleep(2)
    time.sleep(2)
    s = snapshot(win)
    if box_text(s) != text:
        if box_text(s).strip():
            raise Busy("the box changed before the press; not pressed")
        raise Unseen(time.time())  # our words left the box without us: someone may have sent them
    button = main_send_button(s)
    words, shown = same_words(text), entries(s, MAIN_LIST)
    if shown is None:
        raise Refused("the message list is not shown; not pressed")
    if time.monotonic() - start > PRESS_DEADLINE:
        raise Refused("too slow; not pressed")
    at = time.time()
    if ours_in(shown, words, at):
        raise Refused("that message is already there; not pressed")
    click_error = ""
    try:
        call("click", {**win, "element_token": button["element_token"]})  # once, never retried
    except SignIn as exc:
        raise Unseen(at, str(exc)) from None
    except Refused as exc:
        click_error = str(exc)
    except Exception:
        pass  # the message list below decides
    end = time.monotonic() + POST_WAIT
    while time.monotonic() < end:
        time.sleep(2)
        try:
            if ours_in(entries(snapshot(win), MAIN_LIST) or [], words, at):
                return {"pressed": True, "at": at}
        except SignIn as exc:
            raise Unseen(at, str(exc)) from None
        except Exception:  # after a press, no fault may read as "not sent"
            pass
    raise Unseen(at, click_error)


# ---- last-reply -------------------------------------------------------------------------------

def shown_time(label):
    """Calendar labels denote past days, never a new delivery."""
    m = STAMP.fullmatch(label)
    if not m:
        return None
    word, hour, minute, second, half = m.groups()
    today = date.fromtimestamp(time.time())
    day = today - timedelta(days=word == "Yesterday")
    if word not in ("Today", "Yesterday"):
        try:
            day = datetime.strptime(f"{word[:-2]} {today.year}", "%b %d %Y").date()
            if day >= today:
                day = day.replace(year=today.year - 1)
        except ValueError:
            return None
    hour = int(hour) % 12 + (12 if half == "P" else 0)
    return int(datetime(day.year, day.month, day.day, hour, int(minute), int(second)).timestamp())


def entries(s, list_label):
    """The messages of one list, or None if that list is not shown. The author is carried forward."""
    elements = s["elements"]
    at = [i for i, e in enumerate(elements)
          if e["role"] == "AXList" and (e.get("label") or "").startswith(list_label)]
    if not at:
        return None
    if len(at) != 1:
        raise Refused("two message lists of one kind")
    depth = elements[at[0]]["depth"]
    out, author, button, body = [], None, None, False
    leaf_depth = None
    for e in elements[at[0] + 1:]:
        if e["depth"] <= depth:
            break
        if leaf_depth is not None and e["depth"] > leaf_depth:
            continue
        role, label = e["role"], e.get("label")
        if role == "AXGroup":
            leaf_depth = None
            if e["depth"] == depth + 1:
                button, body = None, False
            continue
        # Only layout groups are transparent. Controls repeat their text below.
        leaf_depth = e["depth"]
        stamp = shown_time(label or "") if role == "AXLink" else None
        if role == "AXStaticText" and label is not None:
            body = body and not re.fullmatch(r"\d+ repl(y|ies)", label)  # the thread's divider
            if body:
                out[-1]["text"] += label
            continue
        body = False
        if role == "AXStaticText":  # the separator between an author's name and their first time link
            author = button or author
        elif role == "AXButton":
            button = label
            if label in (ME, DOT):
                author = label
            elif out and re.match(r"\d+ repl", label or ""):
                out[-1]["replies"] = e["element_token"]
        elif stamp is not None:
            out.append({"author": author, "t": stamp, "text": "", "replies": None})
            button, body = None, True
    return out


def last_reply(after: float, path: str, code: str | None = None) -> dict[str, str | bool | None]:
    words = same_words(Path(path).read_text())
    win = find_window()
    main = entries(snapshot(win), MAIN_LIST)
    if main is None:
        raise Refused("the message list is not shown")
    ours = ours_in(main, words, after)
    if len(ours) != 1:
        raise Refused("our message is not in view exactly once")
    parent = ours[0]
    token = reply_code_pattern(code) if code else None
    missing_code = False

    def our_thread(s):
        found = entries(s, THREAD_LIST)
        if found and found[0]["author"] == ME and found[0]["t"] == parent["t"] and same_words(found[0]["text"]) == words:
            return found[1:]
        return None

    def valid(messages):
        nonlocal missing_code
        # "after < t" drops a reply shown in the press's own second: Dot never answers that fast
        good = []
        for m in messages:
            text = m["text"]
            if m["author"] != DOT or not after < m["t"] <= time.time() + 1 or not re.match(r"KEEPER\b", text):
                continue
            if token and not token.search(text):
                missing_code = True
            else:
                good.append(m)
        return good

    here = []
    for later in main[main.index(parent) + 1:]:
        if not token and later["author"] == ME:
            break
        here.append(later)
    good = valid(here)
    if not good and parent["replies"]:
        replies = our_thread(snapshot(win))
        if not replies:
            fresh = entries(snapshot(win), MAIN_LIST) or []  # element tokens die with each snapshot
            hits = [m for m in ours_in(fresh, words, after) if m["t"] == parent["t"]]
            if len(hits) != 1 or not hits[0]["replies"]:
                raise Refused("our replies button is not there exactly once")
            call("click", {**win, "element_token": hits[0]["replies"]})
            end = time.monotonic() + 15
            while not replies and time.monotonic() < end:
                time.sleep(2)
                replies = our_thread(snapshot(win))
        if not replies:
            raise Refused("our thread could not be read")
        good = valid(replies)
    if good:
        newest = max(good, key=lambda m: m["t"])
        return {"ts": str(newest["t"]), "text": newest["text"]}
    if missing_code:
        return {"reply": None, "missing_code": True}
    return {"reply": None}


@contextmanager
def chrome_lock(path):
    if not os.environ.get("POPCORN_CHROME_SOCKET"):
        yield
        return

    sidecar = path.with_name(path.name + ".popcorn")
    try:
        lock = sidecar.lstat()
        owned = stat.S_IMODE(path.lstat().st_mode) == LOCK_MODE
    except FileNotFoundError:
        owned = False
    if owned:
        # Door and keeper pass their existing flock descriptor when sending.
        for entry in os.listdir("/dev/fd"):
            if not entry.isdigit() or int(entry) < 3:
                continue
            fd = int(entry)
            try:
                opened = os.fstat(fd)
            except OSError:
                continue
            if (opened.st_dev, opened.st_ino) == (lock.st_dev, lock.st_ino):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                yield
                return
    with dot_lock(path) as fd:
        if fd is None:
            raise Busy("Dot is locked by another job")
        yield


def main(argv):
    global TITLE, BOX, MAIN_LIST, THREAD_LIST, ME, DOT
    try:
        settings_file = None
        if argv[:1] == ["--settings"]:
            settings_file = argv[1] if len(argv) > 1 else ""
            argv = argv[2:]
        try:
            _, settings = load_settings(settings_file)
        except ValueError as exc:
            raise Refused(str(exc)) from None
        ME, DOT = settings["sender_name"], settings["dot_name"]
        TITLE = f"{DOT} (DM)"
        BOX = f"Message to {DOT}"
        MAIN_LIST = f"{DOT} (direct message"
        THREAD_LIST = f"Thread with {DOT.replace('-', '')} ("
        with chrome_lock(Path(settings["lock_dir"])):
            if len(argv) == 3 and argv[0] == "deliver":
                result = deliver(argv[1], argv[2])
            elif (len(argv) in (5, 7) and argv[:2] == ["last-reply", "--after"]
                  and argv[3] == "--message"
                  and (len(argv) == 5 or (argv[5] == "--code" and argv[6]))):
                result = last_reply(float(argv[2]), argv[4], argv[6] if len(argv) == 7 else None)
            elif argv == ["box"]:
                result = look()
            else:
                raise Refused("usage: deliver FILE MARKER | last-reply --after TS --message FILE [--code CODE] | box")
    except SignIn as exc:
        if str(exc):
            print(exc)
        return SIGN_IN
    except Unseen as exc:
        print(json.dumps({"unseen_at": exc.at}))
        if exc.sign_in_notice:
            print(exc.sign_in_notice, file=sys.stderr)
        return UNSEEN
    except Exception as exc:  # every failure is a short reason and a nonzero exit, never a success line
        print(f"refused: {exc}" if isinstance(exc, Refused) else f"refused: {type(exc).__name__}")
        return BUSY if isinstance(exc, Busy) else 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
