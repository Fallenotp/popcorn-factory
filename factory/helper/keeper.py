"""Keeper for the Popcorn factory line: a check on a timer, not a chat.

It reads only facts this Mac owns (the task list and verdict files at one commit of the line branch,
and the time this script itself first saw each pushed branch tip) and, when a rule trips, sends head
Dot ONE sentence from the fixed list below on the owner's behalf. No text that Dot, an agent or
a web page wrote ever reaches a message: the only thing filled in is task ids from our own task list.

Invariants (each has a test in test_keeper.py):
  1. Facts come from one commit, resolved by its full ref name. Facts that do not parse stop the pass.
  2. A task is judged by matching the verdict's commit to the branch tip, never by comparing clocks.
  3. An attempt is written to the ledger before the Slack window is touched. No ledger write, no send.
  4. Attempts count for the rate limits. Only a timely Slack reply proves arrival. The nudge is typed and the
     reply is read through the Slack desktop window (slack_window.py): no key, API or connector.
  5. One keeper at a time (a file lock on the state folder). A dry run never writes the ledger.
  7. One clock. Every wait and every limit is measured on the Mac's own running time since it was switched on
     (time.monotonic), from moments the keeper itself saw. The wall clock and the times written in commits and
     verdict files decide nothing, so moving the clock changes nothing. A restarted Mac stops the run.
  6. Two consecutive failed attempts or two consecutive unverified attempts require a person.
  8. One reminder per stall: once a message is, or may be, in the chat, its rule stays quiet until a push or a
     verdict shows progress.
  9. Words in the Slack box that the sender did not type are never typed over, sent or recorded. Nothing was
     sent, so no limit is used; it is reported once per busy spell. A box that cannot be read is not taken as
     busy for ever: after BOX_UNREAD_WAIT that is reported once, and the looks go on.
 10. A report is logged before it is remembered as made, so a crash repeats it rather than loses it.

Start it BEFORE the start message goes to Dot, so stray branches already there are not blamed on the job.
usage: keeper.py --repo GATE_CHECKOUT --state DIR [--settings FILE] [--line factory/popcorn-line] [--project NAME --job JOB] [--send] [--run-gate GATE_PY [--gate-after SECONDS]] [--loop SECONDS]
       keeper.py --wait-for-person --state DIR
"""
import argparse
import fcntl
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import ExitStack, suppress
from datetime import datetime
from decimal import Decimal
from pathlib import Path

if sys.flags.isolated:  # -I leaves the script's own folder off the import path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from popcorn_settings import SETTINGS_ENV, dot_lock, load_settings, new_reply_code

COOLDOWN = 20 * 60        # one attempt per rule per this many seconds
MAX_PER_HOUR = 4          # hard cap on attempts, all rules together
MAX_PER_RUN = 20          # hard cap on attempts for one job
READY_WAIT = 20 * 60      # a ready task with no push for this long
QUIET_WAIT = 10 * 60      # ...while nothing at all was pushed or judged for this long
REFUSED_WAIT = 15 * 60    # a refused task with no new push for this long
GATE_WAIT = 12 * 60       # a pushed tip the gate has not judged for this long: our problem, not Dot's
NUDGES = 3                # "carry on" attempts with no push in between before the keeper goes quiet
REPLY_WAIT = 3 * 60       # time allowed for Dot to answer in Slack
LISTEN_EVERY = 5 * 60     # after Dot's first answer, look this often for a later BLOCKED
DELIVER_TIMEOUT = 6 * 60  # slow typing: slack_window stops pressing at 270 s and finishes inside this
READ_TIMEOUT = 150        # window reads plus opening one thread
TAIL = 30 * 60            # keep watching for plan changes after every task passes
MAX_FACT_AGE = 30         # seconds since the fetch finished
NEEDS_WAIT = 10 * 60      # ...or this long if it needs another task (25 of 28 real ones were in by 7.3 minutes)
MAX_ROW_WAIT = 240        # a task row's own "ready_wait_minutes", 1 to this, replaces either
UNCLEAR_WAIT = 20 * 60    # a send nobody could see is looked for this long, then reported once
BUSY, UNSEEN, SIGN_IN = 3, 6, 7   # slack_window.py exit codes
SIGN_IN_NOTICE = "Slack needs you to sign in again."
BOX_BUSY = "the Slack box holds words the keeper did not type: nothing sent, waiting"
BOX_UNREAD_WAIT = 20 * 60  # looks at a busy box that fail for this long are reported once
BOX_UNREAD = "the Slack box could not be read for 20 minutes: nothing sent, still looking"
MARKER = "Popcorn factory line"  # in every sentence and in the start message: how the sender knows Dot's conversation
ID = re.compile(r"[a-z0-9_-]{1,40}")       # task ids: the only thing ever filled into a sentence
SHA = re.compile(r"[0-9a-f]{40}")
BLOCKED = re.compile(r"KEEPER(?: \S+)? BLOCKED\b")  # Dot cannot go on, and says why
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")

MESSAGES = {
    "OFF_PLAN": "On the Popcorn factory line a branch was pushed that is not a task in factory/tasks.json, and the gate refused it. Stop that work now. Do only the tasks in factory/tasks.json, on branches named dot/<task id>. Do not add tasks.",
    "REFUSED_IDLE": "On the Popcorn factory line these tasks have a REFUSED verdict and no new push since: {ids}. For each one, read factory/verdicts/<task id>.json on factory/popcorn-line, fix exactly the faults listed, on the same branch, and push again.",
    "READY_IDLE": "On the Popcorn factory line these tasks are ready (everything they need has PASSED) and have no push yet: {ids}. If an agent is already working on one, leave it alone. Start a fresh agent only for the ones nobody is working on. Do not build them yourself and do not wait for me.",
}
REPLY_REQUEST = "Answer in the Slack DM in one line that starts with the word KEEPER."
MESSAGES = {rule: text + " " + REPLY_REQUEST for rule, text in MESSAGES.items()}
ORDER = ["OFF_PLAN", "REFUSED_IDLE", "READY_IDLE"]
assert all(MARKER in text for text in MESSAGES.values())


def judged_name(name):
    """The gate's own rule (factory/gate.py safe_task_id) for which dot/<name> branches it judges."""
    return bool(name) and all(c.isalnum() or c in "-_" for c in name)


class BadFacts(Exception):
    """The plan or a verdict on the line branch does not parse. Nothing is decided on bad facts."""


class FetchFailed(BadFacts):
    """Origin could not be refreshed."""


# ---- pure rules -------------------------------------------------------------------------------
# facts = {"tasks": [{"id", "needs"}], "status": {id: {"kind": passed|refused|unjudged|none, "since": epoch}},
#          "strays": [tip, ...] (off-plan tips the gate has refused),
#          "started_at": epoch, "fetched_at": epoch, "now": epoch, "first_seen": {id: epoch}}
# The ledger folds to one record per attempt. Only ARRIVED is proof of a live send.
# "posted": the sender saw the message in the chat. "unclear": it may be there. "BUSY": nothing was touched.

def _said(e):
    """Is the message, or may it be, in the chat?"""
    return e.get("status") in ("ARRIVED", "SIMULATED") or bool(e.get("posted") or e.get("unclear"))


def _activity(facts):
    return max([facts["started_at"], facts.get("last_push", 0),
                *(s["since"] for s in facts["status"].values() if s["kind"] != "none")])


def _tripped(facts, now, ledger):
    """Rule name -> task ids (may be empty) for every rule that is true and not yet said."""
    tasks, status = facts["tasks"], facts["status"]
    said = [e for e in ledger if _said(e)]
    passed = {t["id"] for t in tasks if status[t["id"]]["kind"] == "passed"}
    if tasks and len(passed) == len(tasks):
        return {}
    out = {}
    called_out = {tip for e in said if e["rule"] == "OFF_PLAN" for tip in e.get("strays", [])}
    if set(facts["strays"]) - called_out:
        out["OFF_PLAN"] = []
    activity = _activity(facts)
    nudged = {r: sum(1 for e in ledger if e["rule"] == r and e["at"] >= activity) for r in ORDER}
    held = {e["rule"] for e in said if e["at"] >= activity}
    stuck = sorted(i for i, s in status.items() if s["kind"] == "refused" and now - s["since"] > REFUSED_WAIT)
    if stuck and nudged["REFUSED_IDLE"] < NUDGES and "REFUSED_IDLE" not in held:
        out["REFUSED_IDLE"] = stuck
    if now - activity > QUIET_WAIT:
        idle = []
        for task in tasks:
            if status[task["id"]]["kind"] != "none" or not all(n in passed for n in task["needs"]):
                continue
            ready_since = max([facts["first_seen"][task["id"]],
                               *(status[n]["since"] for n in task["needs"])])
            if now - ready_since > task.get("wait", NEEDS_WAIT if task["needs"] else READY_WAIT):
                idle.append(task["id"])
        if idle and nudged["READY_IDLE"] < NUDGES and "READY_IDLE" not in held:
            out["READY_IDLE"] = sorted(idle)
    return out


def decide(facts, now, ledger, last_arrived=None, last_attempt=None):
    """Return a send choice, an escalation, or None."""
    fetched_at = facts.get("fetched_at")
    observed_at = facts.get("now")
    if (type(fetched_at) not in (int, float) or type(observed_at) not in (int, float)
            or not 0 <= fetched_at <= observed_at <= now):
        return None
    last_attempt = last_attempt if last_attempt is not None else (ledger[-1] if ledger else {})
    if last_attempt.get("pending"):
        return None
    if len(ledger) >= 2:
        status = last_attempt.get("status")
        if status == ledger[-2].get("status"):
            if status == "NOT ARRIVED":
                return "DOT_UNREACHED", None
            if status == "UNKNOWN":
                return "UNKNOWN", None
    ended = [(e["rule"], e.get("until", e["at"])) for e in ledger]  # limits run from when the attempt ended
    if len(ledger) >= MAX_PER_RUN or sum(1 for _, at in ended if now - at < 3600) >= MAX_PER_HOUR:
        return None
    if any(at > now for _, at in ended):
        return None  # the clock went backwards: say nothing until it has caught up
    tripped = _tripped(facts, now, ledger)
    for rule in ORDER:
        if rule not in tripped or any(now - at < COOLDOWN for r, at in ended if r == rule):
            continue
        idle = (rule in ("READY_IDLE", "REFUSED_IDLE") and last_arrived is not None
                and facts.get("last_push", facts["started_at"]) <= last_arrived)
        wait = READY_WAIT if rule == "READY_IDLE" else REFUSED_WAIT
        if idle and now - last_arrived < wait:
            continue
        ids = tripped[rule]
        if not all(isinstance(i, str) and ID.fullmatch(i) for i in ids):
            raise BadFacts("a non-plain task id reached message selection")
        text = MESSAGES[rule].replace("{ids}", ", ".join(ids))
        return ("DOT_IDLE", (rule, text)) if idle else (rule, text)
    return None


def needs_a_person(facts, now, ledger):
    """Parked tasks, and tasks still stuck after the keeper's reminder. A flag in the log, never a message."""
    status = facts["status"]
    activity = _activity(facts)
    spent = set()
    for r in ("REFUSED_IDLE", "READY_IDLE"):
        tried = [e for e in ledger if e["rule"] == r and e["at"] >= activity]
        if len(tried) >= NUDGES or any(_said(e) and not e.get("unclear") and now - e.get("until", e["at"]) > READY_WAIT
                                       for e in tried):
            spent.add(r)
    out = [i for i, s in status.items() if s["kind"] == "parked"]
    if "REFUSED_IDLE" in spent:
        out += [i for i, s in status.items() if s["kind"] == "refused"]
    if "READY_IDLE" in spent:
        out += [i for i, s in status.items() if s["kind"] == "none"]
    return sorted(out)


def halted(facts):
    """The parked ids, if nothing else can move: every task passed, parked, or not started behind a parked one."""
    status = facts["status"]
    parked = {i for i, s in status.items() if s["kind"] == "parked"}
    stuck = set(parked)
    while more := {t["id"] for t in facts["tasks"] if t["id"] not in stuck
                   and status[t["id"]]["kind"] == "none" and stuck.intersection(t["needs"])}:
        stuck |= more
    over = all(i in stuck or s["kind"] == "passed" for i, s in status.items())
    return sorted(parked) if over else []


def flag(entry, what):
    """Add to what needs a person; never replace what is already there."""
    entry["needs_a_person"] = [*entry.get("needs_a_person", []), what]


def flag_sign_in(entry, output):
    entry["slack_exit"] = SIGN_IN
    if output.strip() == SIGN_IN_NOTICE:
        flag(entry, SIGN_IN_NOTICE)


def gate_alarm(facts, now):
    """Task ids whose pushed tip the gate has not judged in time. Never a Dot message."""
    return sorted(i for i, s in facts["status"].items() if s["kind"] == "unjudged" and now - s["since"] > GATE_WAIT)


# ---- refreshing origin and reading facts ------------------------------------------------------

def boot_id():
    if sys.platform == "linux":
        with suppress(OSError, UnicodeError):
            if boot := BOOT_ID_PATH.read_text(encoding="ascii").strip():
                return boot
        raise BadFacts("the start-up id could not be read")
    try:
        run = subprocess.run(["sysctl", "-n", "kern.bootsessionuuid"], capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        raise BadFacts("this Mac's start-up id could not be read in time (TIMEOUT)") from None
    if run.returncode != 0 or not run.stdout.strip():
        raise BadFacts("this Mac's start-up id could not be read")
    return run.stdout.strip()


def git(repo, *args):
    try:
        run = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise BadFacts("git " + " ".join(args[:2]) + ": timed out (TIMEOUT)") from None
    if run.returncode != 0:
        raise BadFacts("git " + " ".join(args[:2]) + ": " + run.stderr.strip()[:160])
    return run.stdout


def _verdict(raw, where, name):
    try:
        v = json.loads(raw)
        at = datetime.fromisoformat(v["judged_at"])
        ok = v["task"] == name and v["verdict"] in ("PASSED", "REFUSED", "PARKED") and bool(SHA.fullmatch(v["commit"])) and at.tzinfo is not None
    except (ValueError, KeyError, TypeError) as exc:
        raise BadFacts(f"{where}: {type(exc).__name__}") from None
    if not ok:
        raise BadFacts(f"{where}: not a verdict the gate writes")
    refused = v.get("refused_after_pass")
    return {"verdict": v["verdict"], "commit": v["commit"], "judged_at": at.timestamp(),
            "refused_after_pass": refused if isinstance(refused, list) else []}


def read_facts(repo, line, memory, now=None, *, gate_after=None):
    """now=None (the live path): the moment is taken after the last read, so a slow read cannot shorten a wait."""
    try:
        git(repo, "fetch", "--prune", "origin")
    except (BadFacts, OSError) as exc:
        raise FetchFailed("FETCH FAILED: " + str(exc)[:160]) from None
    fetched_at = time.monotonic() if now is None else now
    memory.pop("failed_fetches", None)
    # The full ref name: a tag called origin/<line> must not be able to stand in for the branch.
    commit = git(repo, "rev-parse", "--verify", f"refs/remotes/origin/{line}^{{commit}}").strip()
    try:
        rows = json.loads(git(repo, "show", f"{commit}:factory/tasks.json"))["tasks"]
        tasks = [{"id": t["id"], "needs": t.get("needs", [])} for t in rows]
    except (ValueError, KeyError, TypeError) as exc:
        raise BadFacts(f"factory/tasks.json: {type(exc).__name__}") from None
    ids = [t["id"] for t in tasks]
    if not all(isinstance(i, str) and ID.fullmatch(i) for i in ids) or len(set(ids)) != len(ids):
        raise BadFacts("factory/tasks.json: a task id is repeated or is not a plain name")
    if not all(isinstance(t["needs"], list) and all(isinstance(n, str) and n in ids for n in t["needs"]) for t in tasks):
        raise BadFacts("factory/tasks.json: a task's needs is not a list of ids on the plan")
    bad_waits = []
    for task, row in zip(tasks, rows):
        minutes = row.get("ready_wait_minutes")
        if type(minutes) is int and 1 <= minutes <= MAX_ROW_WAIT:
            task["wait"] = minutes * 60
        elif "ready_wait_minutes" in row:
            bad_waits.append(task["id"])  # the default applies; never a reason to stop

    verdicts = {}
    assembly_inputs = None
    for row in git(repo, "ls-tree", "-z", commit, "factory/verdicts/").split("\0"):
        meta, _, path = row.partition("\t")
        name = path[len("factory/verdicts/"):]
        if meta.split()[1:2] != ["blob"] or not name.endswith(".json") or not judged_name(name[:-5]):
            continue  # only <name>.json files count; nothing else can stand in for one
        raw = git(repo, "show", f"{commit}:{path}")  # a read that fails stops the pass, whoever's file it is
        if gate_after is not None and name == "_assembly.json":
            try:
                assembly = json.loads(raw)
            except ValueError:
                assembly = None
            if isinstance(assembly, dict):
                assembly_inputs = assembly.get("inputs")
        try:
            verdicts[name[:-5]] = _verdict(raw, path, name[:-5])
        except BadFacts:
            if name[:-5] in ids:
                raise  # a broken verdict for a task on the plan stops the pass; others are not our job's

    tips = {}
    refs = git(repo, "for-each-ref", "--format=%(refname)%00%(objectname)", "refs/remotes/origin/dot/")
    now = time.monotonic() if now is None else now  # the last read is done
    if memory.get("refs") != refs:  # any branch under dot/ pushed, moved or removed, whatever its name: not silence
        memory["refs"], memory["last_change"] = refs, now
    for row in refs.splitlines():
        ref, _, tip = row.partition("\0")
        name = ref[len("refs/remotes/origin/dot/"):]
        if judged_name(name):  # the gate only judges dot/<name>; nested names are not its business either
            tips[name] = tip
    if "seen" not in memory:  # first pass: off-plan branches already here are older than this job
        memory["old_strays"] = sorted(f"{name}:{tip}" for name, tip in tips.items() if name not in ids)
    seen = memory.setdefault("seen", {})  # name -> [tip, the time WE first saw it]; commit dates are not trusted
    for name in seen.keys() - tips.keys():
        del seen[name]
    for name, tip in tips.items():
        if seen.get(name, [None])[0] != tip or (gate_after is not None and seen[name][1] > now):
            seen[name] = [tip, now]

    judged = memory.setdefault("judged", {})  # id -> [commit, verdict, the time WE first saw that verdict]
    first_seen = memory.setdefault("first_seen", {})
    status = {}
    for i in ids:
        first_seen.setdefault(i, now)
        v, tip = verdicts.get(i), tips.get(i)
        if v and judged.get(i, [None, None])[:2] != [v["commit"], v["verdict"]]:
            judged[i] = [v["commit"], v["verdict"], now]
        if v and v["verdict"] == "PASSED":
            status[i] = {"kind": "passed", "since": judged[i][2]}
        elif v and v["verdict"] == "PARKED":  # the gate will not look again: a person's turn, never a reminder
            status[i] = {"kind": "parked", "since": judged[i][2]}
        elif tip and (not v or v["commit"] != tip):
            status[i] = {"kind": "unjudged", "since": seen[i][1]}
        elif v and tip:  # refused at this very tip, still there; the wait runs from whichever we saw later
            status[i] = {"kind": "refused", "since": max(judged[i][2], seen[i][1])}
        else:
            status[i] = {"kind": "none", "since": 0}
    strays = sorted(f"{name}:{tip}" for name, tip in tips.items()  # never put in a message: a key to count by
                    if name not in ids and f"{name}:{tip}" not in memory.get("old_strays", [])
                    and verdicts.get(name, {}).get("verdict") in ("REFUSED", "PARKED") and verdicts[name]["commit"] == tip)
    facts = {"tasks": tasks, "status": status, "strays": strays, "fetched_at": fetched_at, "first_seen": first_seen,
             "last_push": memory["last_change"], "now": now, "bad_waits": bad_waits,
             "started_at": memory.setdefault("started_at", now)}
    if gate_after is not None:
        pending = []
        for ident in ids:
            verdict = verdicts.get(ident, {})
            tip = tips.get(ident)
            if (tip and verdict.get("verdict") != "PARKED" and verdict.get("commit") != tip
                    and tip not in verdict.get("refused_after_pass", [])):
                pending.append(ident)
        due = sorted(ident for ident in pending if now - seen[ident][1] >= gate_after)
        inputs = {ident: verdicts[ident]["commit"] for ident in ids if status[ident]["kind"] == "passed"}
        assembly_pending = bool(inputs) and len(inputs) == len(ids) and inputs != assembly_inputs
        if inputs and len(inputs) == len(ids):
            previous, since = memory.get("gate_assembly", [None, now])
            since = min(since, now) if previous == inputs else now
            memory["gate_assembly"] = [inputs, since]
            if assembly_pending and not due and now - since >= 3 * gate_after:
                due = "whole build"
        else:
            memory.pop("gate_assembly", None)
        facts.update(gate_pending=bool(pending) or assembly_pending, gate_due=due)
    return facts


# ---- the state folder: ledger first --------------------------------------------------------------

def read_ledger(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]  # a broken line raises: no send


def append_ledger(path, entry):
    with open(path, "a") as fh:
        fh.write(json.dumps(entry) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def save_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


# ---- the sender: the Slack desktop window ---------------------------------------------------------

OUTGOING = "outgoing.txt"
DOT_LOCK = None  # set from the private settings before the first pass


def send_to_dot(text, state):
    """Hold Dot's lock for one sender attempt."""
    with ExitStack() as stack:
        try:
            fd = stack.enter_context(dot_lock(DOT_LOCK))
        except OSError as exc:
            return {"result": "window send not started: " + _error(exc)}
        if fd is None:
            return {"result": "Dot is locked by another job"}
        msg = state / OUTGOING  # only rewritten by the next send, which never happens while a reply is awaited
        try:
            msg.write_text(text + "\n")
        except OSError as exc:
            return {"result": "window send not started: " + _error(exc)}
        try:
            run = subprocess.run([sys.executable, str(Path(__file__).with_name("slack_window.py")),
                                  "deliver", str(msg), MARKER],
                                 capture_output=True, text=True, timeout=DELIVER_TIMEOUT, pass_fds=(fd,))
        except subprocess.TimeoutExpired:
            return {"result": "window send failed: TIMEOUT", "unclear": True}
        output = run.stdout.strip()
        result = {"result": "window send failed", "dot_exit": run.returncode}
        if run.returncode == BUSY:
            return {"result": BOX_BUSY, "busy": True}
        if run.returncode == SIGN_IN:
            return {"result": "Slack is paused for sign-in", "slack_exit": SIGN_IN,
                    "sign_in_notice": SIGN_IN_NOTICE if output == SIGN_IN_NOTICE else ""}
        if run.returncode != 0:
            if run.returncode == UNSEEN or run.returncode < 0:  # pressed, or killed somewhere near the press
                result.update(result="send unclear", unclear=True)
                if run.returncode == UNSEEN and run.stderr.strip() == SIGN_IN_NOTICE:
                    result["sign_in_notice"] = SIGN_IN_NOTICE
                try:
                    result["sent_at"] = format(Decimal(str(float(json.loads(output)["unseen_at"]))), "f")
                except (ValueError, KeyError, TypeError):
                    pass
            return {**result, "dot_output": output[:300]}
        try:
            if len(output.splitlines()) != 1:
                raise ValueError("expected one JSON line")
            press = json.loads(output)
            sent_at = press["at"]
            if (press["pressed"] is True
                    and type(sent_at) in (int, float) and math.isfinite(sent_at) and sent_at > 0):
                return {"result": "awaiting Slack reply", "sent_at": format(Decimal(str(sent_at)), "f")}
        except (ValueError, KeyError, TypeError, OverflowError):
            pass
        return {**result, "result": "invalid press report", "unclear": True, "dot_output": output[:300]}


def look_at_box(entry):
    """Check the box during a busy spell and forward a sign-in notice."""
    try:
        run = subprocess.run([sys.executable, str(Path(__file__).with_name("slack_window.py")), "box"],
                             capture_output=True, text=True, timeout=READ_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return "unread"
    if run.returncode == SIGN_IN:
        flag_sign_in(entry, run.stdout)
    return {0: "empty", BUSY: "busy", SIGN_IN: "sign-in"}.get(run.returncode, "unread")


def forget_box(memory):
    """Close the busy spell. True if there was one."""
    return bool([memory.pop(k) for k in ("box_busy", "box_unread_since", "box_unread_reported") if k in memory])


def settle_unclear(ledger, ledger_file, facts, now, entry, state, project=None):
    """A send nobody could see: unless progress settles it, look again (reading only), then say so once."""
    for i, attempt in enumerate(ledger):
        if (not attempt.get("unclear") or attempt.get("reported") or attempt.get("pending")
                or attempt["at"] < _activity(facts)):
            continue
        if now - attempt.get("until", attempt["at"]) >= UNCLEAR_WAIT:
            updated = {**attempt, "reported": True}
            # Said before it is marked as said: a crash can repeat this line, never lose it.
            _log(state, {**entry, "needs_a_person": [*entry.get("needs_a_person", []), "SEND UNCLEAR"]})
        elif i == len(ledger) - 1 and "sent_at" in attempt:  # outgoing.txt still holds this message
            looked = check_reply(attempt, now, entry, state, project)
            if entry.get("slack_exit") == SIGN_IN:
                return
            if looked["status"] != "ARRIVED":
                continue
            updated = {**looked, "unclear": False}
            entry["arrival"] = "ARRIVED"
        else:
            continue
        append_ledger(ledger_file, updated)
        ledger[i] = updated


def listen_on(ledger, ledger_file, facts, now, entry, state, memory, project=None):
    """Dot may answer "checking" first and BLOCKED later: keep looking, reading only, until the job moves."""
    last = ledger[-1]
    if (last.get("status") != "ARRIVED" or "sent_at" not in last or last.get("blocked") or last["at"] < _activity(facts)
            or now - max(last["arrived_at"], memory.get("listened_at", 0)) < LISTEN_EVERY):
        return
    memory["listened_at"] = now
    heard = {}  # a look that fails is no news: the next one tries again
    check_reply(last, now, heard, state, project, late=True)
    if BLOCKED.match(heard.get("reply", "")):
        # Said before it is marked as said: a crash can repeat this line, never lose it.
        _log(state, {**entry, "reply": heard["reply"], "rule": last["rule"]})
        ledger[-1] = {**last, "blocked": True}
        append_ledger(ledger_file, ledger[-1])


def check_reply(attempt, now, entry, state, project=None, late=False):
    """Poll once. The monotonic deadline controls waiting, Slack timestamps control proof."""
    after = attempt["sent_at"]
    expired = now - attempt["until"] >= REPLY_WAIT
    code = attempt.get("code")
    if project and not code:
        return {**attempt, "status": "NOT ARRIVED", "pending": False} if expired else attempt
    code_args = ["--code", code] if code else []
    try:
        run = subprocess.run([sys.executable, str(Path(__file__).with_name("slack_window.py")),
                              "last-reply", "--after", after,
                              "--message", str(state / OUTGOING), *code_args],
                             capture_output=True, text=True, timeout=READ_TIMEOUT)
        if run.returncode == SIGN_IN:
            flag_sign_in(entry, run.stdout)
            return attempt
        if run.returncode != 0:
            entry["slack_exit"] = run.returncode
        else:
            reply = json.loads(run.stdout)
            if not isinstance(reply, dict):
                raise ValueError("invalid Slack reply")
            if reply.get("reply", True) is not None:
                ts, text = reply["ts"], reply["text"]
                if not isinstance(text, str) or not isinstance(ts, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", ts):
                    raise ValueError("invalid Slack reply")
                elapsed = Decimal(ts) - Decimal(after)
                if 0 < elapsed and (late or elapsed <= REPLY_WAIT) and re.match(r"^KEEPER\b", text):
                    entry["reply"] = text[:1500 if BLOCKED.match(text) else 300]
                    return {**attempt, "status": "ARRIVED", "pending": False,
                            "arrived_at": min(now, attempt["until"] + float(elapsed))}
            if expired:
                return {**attempt, "status": "NOT ARRIVED", "pending": False}
    except subprocess.TimeoutExpired:
        entry["slack_error"] = "TIMEOUT"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        entry["slack_error"] = _error(exc)
    return {**attempt, "pending": False} if expired else attempt


# ---- one pass -----------------------------------------------------------------------------------

def run_gate(args):
    subprocess.run([sys.executable, "-I", args.run_gate, "poll", "--repo", args.repo, "--line", args.line],
                   capture_output=True, timeout=900)


def _tick(args, state, send):
    project = getattr(args, "project", None)
    with open(state / "keeper.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"skipped": "another keeper pass is running"}
        memory_file = state / "memory.json"
        ledger_file = state / ("watch-ledger.jsonl" if getattr(args, "watch", False) else "ledger.jsonl")
        entry = {"at": datetime.now().astimezone().isoformat(timespec="seconds")}  # for the reader only
        stopped = state / "sender-stopped"
        try:
            entry["sender_stopped"] = stopped.read_text()[:300]  # read once; a person may delete it at any moment
        except FileNotFoundError:
            pass
        try:
            memory = json.loads(memory_file.read_text()) if memory_file.exists() else {}
            first_pass = "started_at" not in memory
            gate_after = getattr(args, "gate_after", None)
            if args.run_gate and gate_after is None:
                run_gate(args)
            boot = boot_id()
            if memory.setdefault("boot", boot) != boot:
                raise BadFacts("the computer was restarted since this run began: start a new run in a new state folder")
            if gate_after is None:
                facts = read_facts(args.repo, args.line, memory, None)
            else:
                facts = read_facts(args.repo, args.line, memory, gate_after=gate_after)
                if facts["gate_due"]:
                    save_json(memory_file, memory)
                    entry["took_over"] = facts["gate_due"]
                    run_gate(args)
                    facts = read_facts(args.repo, args.line, memory, gate_after=gate_after)
                entry["_gate_pending"] = facts["gate_pending"]
            now = facts["now"]
        except FetchFailed as exc:
            memory["failed_fetches"] = memory.get("failed_fetches", 0) + 1
            entry["bad_facts"] = str(exc)
            if memory["failed_fetches"] >= 3:
                flag(entry, "FETCH FAILED")
            try:
                save_json(memory_file, memory)
            except OSError as save_error:
                entry["keeper_error"] = _error(save_error)
            _log(state, entry)
            return entry
        except (BadFacts, ValueError, subprocess.TimeoutExpired) as exc:
            entry["bad_facts"] = ("foreground gate timed out (TIMEOUT)" if isinstance(exc, subprocess.TimeoutExpired)
                                  else _error(exc))  # fail closed: nothing is decided, nothing is sent
            _log(state, entry)
            return entry
        watch = getattr(args, "watch", False)  # watch only: keeps its own books as if it had spoken, touches nothing
        live = args.send or watch
        kinds = [s["kind"] for s in facts["status"].values()]
        passed = kinds.count("passed")
        complete = bool(kinds) and passed == len(kinds)
        save_json(memory_file, memory)
        entry.update(passed=passed, tasks=len(kinds), refused=kinds.count("refused"))
        if halted(facts):
            entry["halted"] = halted(facts)
        bad = [i for i in facts.get("bad_waits", []) if i not in memory.get("bad_waits", [])]
        if bad:
            _log(state, {"at": entry["at"], "bad_ready_wait": bad})  # said first, then remembered as said
            memory["bad_waits"] = memory.get("bad_waits", []) + bad
            save_json(memory_file, memory)
        if first_pass or complete:
            if complete or "sender_stopped" in entry or "took_over" in entry:
                _log(state, entry)
            return entry
        ledger = read_attempts(ledger_file)
        if watch:
            for attempt in ledger:
                if attempt.get("delivered") is True and "status" not in attempt:
                    attempt["status"] = "SIMULATED"
        entry.update(gate_late=gate_alarm(facts, now), needs_a_person=needs_a_person(facts, now, ledger))
        if args.send and not watch and ledger and ledger[-1].get("pending"):
            updated = check_reply(ledger[-1], now, entry, state, project)
            if updated != ledger[-1]:
                append_ledger(ledger_file, updated)
                ledger[-1] = updated
                _log(state, {**entry, "arrival": updated["status"], "rule": updated["rule"]})
            if "slack_error" in entry or "slack_exit" in entry:
                _log(state, entry)
                return entry
        if args.send and not watch:
            settle_unclear(ledger, ledger_file, facts, now, entry, state, project)
            if entry.get("slack_exit") == SIGN_IN:
                _log(state, entry)
                return entry
            if ledger:
                listen_on(ledger, ledger_file, facts, now, entry, state, memory, project)
                save_json(memory_file, memory)
        last_arrived = next((e["arrived_at"] for e in reversed(ledger) if e.get("status") == "ARRIVED"), None)
        choice = decide(facts, now, ledger, last_arrived, ledger[-1] if ledger else None)
        if choice and choice[1] is None:
            flag(entry, choice[0])
            choice = None
        elif choice and choice[0] == "DOT_IDLE":
            entry["reason"], choice = "DOT_IDLE", choice[1]
        owed = sorted(_tripped(facts, now, ledger))
        if "sender_stopped" in entry:  # fail closed: a person reads why, checks Dot's window, and deletes the file
            choice = None
        elif owed and len(ledger) >= MAX_PER_RUN:
            entry["out_of_messages"] = owed  # the cap for one job is used up: a person takes over
        if not owed and forget_box(memory):
            save_json(memory_file, memory)  # the job moved: a later busy spell is a new one
        if choice and args.send and not watch and memory.get("box_busy"):
            seen = look_at_box(entry)
            if seen == "sign-in":
                _log(state, entry)
                return entry
            if seen == "empty":
                forget_box(memory)
            else:
                choice = None  # already reported: wait without a word, send nothing
                if seen == "busy":
                    memory.pop("box_unread_since", None)
                elif (now - memory.setdefault("box_unread_since", now) >= BOX_UNREAD_WAIT
                        and not memory.get("box_unread_reported")):
                    _log(state, {**entry, "needs_a_person": [*entry["needs_a_person"], BOX_UNREAD]})
                    memory["box_unread_reported"] = True
            save_json(memory_file, memory)
        if choice:
            if time.monotonic() - facts["fetched_at"] > MAX_FACT_AGE:
                entry["result"] = "facts expired"
                _log(state, entry)
                return entry
            rule, text = choice
            code = None
            if project:
                if rule == "REFUSED_IDLE":
                    text = text.replace("on factory/popcorn-line,", f"on {args.line},")
                code = new_reply_code({attempt["code"] for attempt in ledger if "code" in attempt})
                text += (f" Project {project}, branch {args.line}. Job {args.job}."
                         f" Put the code {code} in your answer.")
            entry.update(rule=rule, text=text)
            if not live:
                entry["result"] = "dry run, not sent"
            elif watch:  # booked as said, so the log shows what a live keeper would have said and when
                append_ledger(ledger_file, {"rule": rule, "at": now, "status": "SIMULATED",
                                            "strays": facts["strays"], "until": now})
                entry["result"] = "watch only, NOT sent"
            else:
                attempt = {"rule": rule, "at": now, "status": "UNKNOWN",
                           "strays": facts["strays"], "unclear": True}  # until the sender says otherwise
                if code:
                    attempt["code"] = code
                append_ledger(ledger_file, attempt)
                if time.monotonic() - facts["fetched_at"] > MAX_FACT_AGE:  # the write itself was slow
                    append_ledger(ledger_file, {**attempt, "status": "VOID", "unclear": False})  # Slack not touched
                    entry["result"] = "facts expired"
                    _log(state, entry)
                    return entry
                try:
                    result = send(text, state)
                except Exception as exc:
                    result = {"result": "sender error: " + _error(exc), "unclear": True}
                if result.get("slack_exit") == SIGN_IN:
                    append_ledger(ledger_file, {**attempt, "status": "VOID", "unclear": False})
                    entry["result"] = result["result"]
                    flag_sign_in(entry, result["sign_in_notice"])
                    _log(state, entry)
                    return entry
                if notice := result.pop("sign_in_notice", ""):
                    flag_sign_in(entry, notice)
                unclear = result.get("unclear", False)
                pending = "sent_at" in result and not unclear
                attempt.update(until=time.monotonic(), pending=pending, unclear=unclear)
                if "sent_at" in result:
                    attempt["sent_at"] = result["sent_at"]
                if pending:
                    attempt["posted"] = True
                elif result.get("busy"):
                    attempt["status"] = "BUSY"
                elif "sent_at" not in result:
                    attempt["status"] = "NOT ARRIVED"
                entry.update({k: v for k, v in result.items() if k != "sent_at"})
                append_ledger(ledger_file, attempt)
                if (ledger and attempt["status"] == "NOT ARRIVED"
                        and ledger[-1].get("status") == "NOT ARRIVED"):
                    flag(entry, "DOT_UNREACHED")
                if result.get("busy"):
                    if not memory.get("box_busy"):
                        entry["quiet"] = False
                        _log(state, entry)  # reported before the flag that says it was
                        memory["box_busy"] = True
                        save_json(memory_file, memory)
                    elif "took_over" in entry:
                        _log(state, entry)
                    return entry
        entry["quiet"] = not choice and not owed and not (ledger and ledger[-1].get("pending"))
        if (choice or entry["gate_late"] or entry["needs_a_person"] or "sender_stopped" in entry
                or "out_of_messages" in entry or "arrival" in entry or "took_over" in entry or args.loop == 0):
            _log(state, entry)
        return entry


def read_attempts(path):
    """Ledger lines folded to one entry per attempt (the line written after the send replaces the one before it)."""
    out = {}
    for e in read_ledger(path):
        out[(e["rule"], e["at"])] = e
    return [e for e in out.values() if e.get("status") not in ("BUSY", "VOID")]  # Slack not sent to: no limit, no hold


def _log(state, entry):
    if "_gate_pending" in entry:
        entry = {key: value for key, value in entry.items() if key != "_gate_pending"}
    with open(state / "keeper-log.jsonl", "a") as log:
        log.write(json.dumps(entry) + "\n")
    print(json.dumps(entry), flush=True)


def _error(exc):
    return f"{type(exc).__name__}: {str(exc)[:160]}"


def tick(args, state, send=send_to_dot):
    """Log pass errors and let the next pass start with a fresh fetch."""
    try:
        return _tick(args, state, send)
    except Exception as exc:
        entry = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "keeper_error": _error(exc)}
        print(json.dumps(entry), flush=True)  # stdout first: the log file itself may be what failed
        try:
            with open(state / "keeper-log.jsonl", "a") as log:
                log.write(json.dumps(entry) + "\n")
        except OSError:
            pass
        return entry


def _terminate(signum, _frame):
    raise SystemExit(128 + signum)


def person_calls(entry):
    for key in ("needs_a_person", "out_of_messages", "parked"):
        labels = entry.get(key)
        if isinstance(labels, list):
            yield from labels
    if "sender_stopped" in entry:
        yield "sender_stopped"


def read_person_log(data):
    counts, calls, latest = {}, {}, {}
    # Each record, including the last, is complete only once it has a newline.
    for line in data.rpartition(b"\n")[0].split(b"\n"):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        progress = {key: entry[key] for key in ("passed", "refused", "tasks") if key in entry}
        if any(key in counts and counts[key] != value for key, value in progress.items()):
            sign_in = calls.get(SIGN_IN_NOTICE)
            calls.clear()
            if sign_in is not None:
                calls[SIGN_IN_NOTICE] = sign_in
        counts.update(progress)
        if entry.get("arrival") == "ARRIVED":
            calls.pop("SEND UNCLEAR", None)
            calls.pop(SIGN_IN_NOTICE, None)
        if entry.get("result") == "awaiting Slack reply":
            calls.pop(SIGN_IN_NOTICE, None)
        for label in person_calls(entry):
            calls.setdefault(label, entry["at"])
        latest = entry
    return latest, calls


def wait_for_person(state):
    path = state / "keeper-log.jsonl"
    lock_path = state / "keeper.lock"
    timeout = 15 * 60
    last_activity = time.monotonic()
    lock_mtime = None
    size = 0
    first_poll = True
    while True:
        now = time.monotonic()
        try:
            with path.open("rb") as log:
                stat = os.fstat(log.fileno())
                if stat.st_size != size:
                    data = log.read()
                    if not first_poll and len(data) > size:
                        last_activity = now
                    size = len(data)
                    latest, calls = read_person_log(data)
                    tasks = latest.get("tasks")
                    if type(tasks) is int and tasks > 0 and latest.get("passed") == tasks:
                        return 0
                    if calls:
                        at = next(iter(calls.values()))
                        print(f"{at} needs a person: {', '.join(calls)}", flush=True)
                        return 3
        except FileNotFoundError:
            size = 0
        first_poll = False
        try:
            mtime = lock_path.stat().st_mtime
        except FileNotFoundError:
            mtime = None
        if mtime is not None and mtime != lock_mtime:
            lock_mtime = mtime
            age = max(0, time.time() - mtime)
            last_activity = max(last_activity, now - age)

        remaining = timeout - (now - last_activity)
        if remaining <= 0:
            print("keeper has shown no sign of life for 15 minutes", flush=True)
            return 4
        time.sleep(min(1, remaining))


def main():
    global DOT_LOCK
    signal.signal(signal.SIGTERM, _terminate)
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo")
    ap.add_argument("--state", required=True)
    ap.add_argument("--settings", metavar="FILE", nargs="?", const="", help=f"private settings file (or {SETTINGS_ENV})")
    ap.add_argument("--wait-for-person", action="store_true", help="watch the keeper log without touching state")
    ap.add_argument("--line", default="factory/popcorn-line")
    ap.add_argument("--project", metavar="NAME", help="project name to include in reminders")
    ap.add_argument("--job", metavar="JOB", help="job name to include in project reminders")
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--watch", action="store_true", help="log what would be said, as if said; never touches Dot")
    ap.add_argument("--run-gate")
    ap.add_argument("--gate-after", type=int, metavar="SECONDS", help="wait for the other gate before taking over")
    ap.add_argument("--loop", type=int, default=0, help="seconds between passes; 0 = one pass")
    args = ap.parse_args()
    if args.project is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ./_-]{0,59}", args.project):
        ap.error("--project must be a plain project name of 1 to 60 characters")
    if args.project is not None and not re.fullmatch(r"[a-z]+(?:-[a-z]+){1,5}", args.job or ""):
        ap.error("--project requires --job with two to six lower-case words joined by hyphens")
    if args.gate_after is not None:
        if args.gate_after < 0:
            ap.error("--gate-after must be a whole number of seconds (0 or more)")
        if not args.run_gate:
            ap.error("--gate-after requires --run-gate")
    state = Path(args.state)
    if args.wait_for_person:
        return wait_for_person(state)
    if args.repo is None:
        ap.error("the following arguments are required: --repo")
    if args.watch and args.send:
        ap.error("--watch and --send do not go together")
    try:
        settings_file, settings = load_settings(args.settings)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    DOT_LOCK = Path(settings["lock_dir"])
    os.environ[SETTINGS_ENV] = settings_file  # the window subprocess uses the same file
    state.mkdir(parents=True, exist_ok=True)
    done_since = None
    while True:
        entry = tick(args, state)
        if (entry.get("tasks") and not entry.get("_gate_pending")
                and (entry["passed"] == entry["tasks"] or "halted" in entry)):
            if done_since is None:
                done_since = time.monotonic()
        else:
            done_since = None
        if args.loop == 0:
            return
        if done_since is not None and time.monotonic() - done_since > TAIL:
            if "halted" in entry:
                _log(state, {"at": entry["at"], "parked": entry["halted"],
                             "result": "keeper finished: the parked tasks need a person, nothing else can move"})
            return
        time.sleep(args.loop)


if __name__ == "__main__":
    sys.exit(main())
