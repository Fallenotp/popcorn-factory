#!/usr/bin/env python3
"""Checks for a project bot: it may read, keep its own notes and call the Popcorn door, nothing else.

  bot_guard.py pre|stop --home HOME     (reads the Claude Code hook JSON on stdin)
  bot_guard.py selftest

A refusal is exit 2 with one stderr line starting "BOT GUARD: ". Claude Code treats any other non-zero exit as
"go on", so every failure inside `pre` ends in a refusal.
"""
import argparse
import datetime
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader
from pathlib import Path

sys.dont_write_bytecode = True
PY = sys.executable
GUARD = os.path.realpath(__file__)
DOOR = os.path.join(os.path.dirname(GUARD), "popcorn_door.py")
ASK_CHECKS = ()
LOCAL_ASK = re.compile(
    r"\b(?:may|can|could) I\b|\bok(?:ay)? to\b|\byour (?:approval|permission|go[- ]?ahead|sign[- ]?off)\b"
    r"|\bplease confirm\b|\blet me know (?:if|whether|which|how)\b|\bdo you want\b|\bwould you like\b"
    r"|\bwaiting on you\b", re.I)
SEND_BACKS = 3
# Set by make_bot.py only, while it proves a fresh home: no log line and no loop count.
DRY = "BOT_GUARD_DRY"
# Whitelist for a whole Bash command: plain words and quoted text the shell cannot expand (zsh runs commands
# from globs and =(...), so a list of bad characters is not enough).
INERT_SHELL = re.compile(r"""(?:[A-Za-z0-9_./:,@%+= -]|'[^']*'|"[^"$`\\]*")+""")
BANNED = (";", "&", "|", ">", "<", "`", "$(", "\n")


def door_line(home, *rest):
    return " ".join([shlex.join([PY, DOOR, "--home", home]), *rest])


def allow(home, tool_input):
    return None


def own_notes(home, tool_input):
    path = tool_input.get("file_path")
    if isinstance(path, str) and os.path.isabs(path):
        real, base = os.path.realpath(path), os.path.realpath(home)
        if real == os.path.join(base, "MEMORY.md") or real.startswith(
                (os.path.join(base, "goals") + os.sep, os.path.join(base, "memory") + os.sep)):
            return None
    return "you may only write MEMORY.md, goals/ and memory/ in your own folder"


def door_only(home, tool_input):
    command = tool_input.get("command")
    if isinstance(command, str) and INERT_SHELL.fullmatch(command) and not any(b in command for b in BANNED):
        words = shlex.split(command)
        # A second --home (or a short form of it) would point the door somewhere else.
        if words[:4] == [PY, DOOR, "--home", home] and not any(w.startswith("--h") for w in words[4:]):
            return None
    return ("the only shell command is the Popcorn door, one line, with no ; & | < > backquote or $( and no $ inside "
            "double quotes")


def bedtime_skill(home, tool_input):
    # The one skill a project bot has a part in. Its steps still go through the door (bedtime).
    return None if tool_input.get("skill") == "going-to-bed" else "the only skill for you is going-to-bed"


TOOLS = {"Read": allow, "Grep": allow, "Glob": allow, "TodoWrite": allow,
         "Write": own_notes, "Edit": own_notes, "Bash": door_only, "Skill": bedtime_skill}


def log(home, kind, tool, detail):
    """Best effort: a failed log line must never turn a refusal into a crash or an allow."""
    if os.environ.get(DRY):
        return
    try:
        try:
            bot = str(json.loads(Path(home, "bot-project.json").read_text())["project"])
        except Exception:
            bot = Path(home).name
        row = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "bot": bot,
               "kind": kind, "tool": str(tool)[:80], "detail": str(detail)[:200]}
        with open(Path(home, "failures.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except Exception:
        pass


def refuse(home, kind, tool, detail, message):
    log(home, kind, tool, detail)
    try:
        line = "BOT GUARD: " + " ".join(message.split())
        sys.stderr.write(line.encode("utf-8", "replace").decode("utf-8") + "\n")
    except Exception:
        pass
    return 2


def go_between(home, why):
    hand = door_line(home, 'hand --id <two-words> --title "<one line>"', "--goal-file",
                     shlex.quote(os.path.join(home, "goals", "<two-words>.txt")),
                     '--must "<what is true when done>" --check "<command that proves it>"')
    bed = door_line(home, "bedtime --reply-id <message id>")
    return (f"you are a go-between and do not do the job yourself: {why}. Hand it to the Popcorn door: {hand} "
            f"For the going-to-bed skill, this one command does your whole part: {bed}")


def pre(home, raw):
    tool = "?"
    try:
        payload = json.loads(raw)
        tool, tool_input = payload["tool_name"], payload["tool_input"]
        if not isinstance(tool, str) or not isinstance(tool_input, dict):
            raise ValueError("tool_name or tool_input has the wrong type")
        rule = TOOLS.get(tool)
        why = rule(home, tool_input) if rule else f"the {tool} tool is not for you"
        if why is None:
            return 0
        detail = tool_input.get("command") or tool_input.get("file_path") or why
        return refuse(home, "do-it-myself", tool, detail, go_between(home, why))
    except BaseException as error:  # fail closed
        return refuse(home, "guard-error", tool, repr(error),
                      go_between(home, "the check could not read this tool call"))


def load(path):
    loader = SourceFileLoader(Path(path).stem, path)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def asks_owner(home, text):
    """The words that ask the owner for something, else None."""
    for path, name in ASK_CHECKS:
        try:
            check = getattr(load(path), name)
            if name == "OWNER_WAIT":
                if hit := check.search(text):
                    return hit.group(0)
            elif check(text) is not None:
                return next((line.strip() for line in text.splitlines() if check(line) is not None), "a wait on him")
        except BaseException as error:
            if not isinstance(error, FileNotFoundError) or error.filename != path:
                log(home, "guard-error", "Stop", f"{name} from {path}: {error!r}")
    hit = LOCAL_ASK.search(text)
    return hit.group(0) if hit else None


def read_counts(path):
    counts = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(counts, dict) or not all(isinstance(n, int) for n in counts.values()):
        raise ValueError("state is not a table of counts")
    return counts


def write_counts(path, counts):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(counts))
    os.replace(tmp, path)


def send_back(home, key):
    """True while this prompt may still be sent back. Any doubt about the count means False, so no endless loop."""
    if os.environ.get(DRY):
        return True
    path = Path(home, ".guard-state.json")
    try:
        try:
            counts = read_counts(path)
        except ValueError:
            write_counts(path, {key: SEND_BACKS})  # this key is at the limit; later prompts count again
            return False
        if counts.get(key, 0) >= SEND_BACKS:
            return False
        write_counts(path, {**counts, key: counts.get(key, 0) + 1})
        return True
    except OSError:
        return False


def clear_count(home, key):
    path = Path(home, ".guard-state.json")
    try:
        counts = read_counts(path)
        if key in counts and not os.environ.get(DRY):
            write_counts(path, {k: n for k, n in counts.items() if k != key})
    except (OSError, ValueError):
        pass


def stop(home, raw):
    try:
        payload = json.loads(raw)
        reply = payload.get("last_assistant_message")
    except Exception as error:  # nothing to judge and no key to count, so let it stop and record why
        log(home, "guard-error", "Stop", repr(error))
        return 0
    if not isinstance(reply, str) or not reply.strip():
        return 0
    key = f"{payload.get('session_id')}|{payload.get('prompt_id') or ''}"
    rest = "\n".join(line for line in reply.splitlines() if not line.lstrip(" \t-*").startswith("Parked:"))
    words = asks_owner(home, rest)
    if words is None:
        if not payload.get("prompt_id"):  # without a prompt id the key is the session: count only asks in a row
            clear_count(home, key)
        return 0
    if not send_back(home, key):
        log(home, "asked-owner-escaped", "Stop", words)
        return 0
    return refuse(home, "asked-owner", "Stop", words, (
        "Use the Popcorn door for work within scope. For an action that requires "
        "owner approval, write one line beginning with Parked: and name the decision."))


def selftest():
    with tempfile.TemporaryDirectory() as tmp:
        home = os.path.join(os.path.realpath(tmp), "bot")
        os.makedirs(os.path.join(home, "goals"))
        os.makedirs(os.path.join(home, ".claude"))
        os.symlink(os.path.realpath(tmp), os.path.join(home, "goals", "out"))

        def tool(name, **tool_input):
            return {"tool_name": name, "tool_input": tool_input}

        def reply(text, prompt):
            return {"last_assistant_message": text, "session_id": "selftest", "prompt_id": prompt}

        status = door_line(home, "status")
        cases = [
            ("Edit of a project file", "pre", tool("Edit", file_path="/example/project/app.py"), 2),
            ("Write of a goal file", "pre", tool("Write", file_path=f"{home}/goals/x.txt"), 0),
            ("Write of the settings", "pre", tool("Write", file_path=f"{home}/.claude/settings.json"), 2),
            ("Write of CLAUDE.md", "pre", tool("Write", file_path=f"{home}/CLAUDE.md"), 2),
            ("Write through a link", "pre", tool("Write", file_path=f"{home}/goals/out/x"), 2),
            ("Agent tool", "pre", tool("Agent", prompt="x"), 2),
            ("the Popcorn door control tool", "pre", tool("mcp__popcorn__popcorn_control"), 2),
            ("door status", "pre", tool("Bash", command=status), 0),
            ("door plus rm", "pre", tool("Bash", command=status + "; rm -rf x"), 2),
            ("git commit", "pre", tool("Bash", command="git commit -m x"), 2),
            ("another home", "pre", tool("Bash", command=status.replace(home, home + "-other")), 2),
            ("garbage input", "pre", "not json", 2),
            ("may I", "stop", reply("May I go ahead and restart it?", "a"), 2),
            ("do you want me to", "stop", reply("Do you want me to hand this to the Popcorn door?", "b"), 2),
            ("waiting on you", "stop", reply("Waiting on you.", "c"), 2),
            ("plain report", "stop", reply("I handed it to the Popcorn door.", "d"), 0),
            ("ask on a Parked line", "stop", reply("Done.\nParked: may I have a sign-in? Sign in once.", "e"), 0),
            *[("send-back before the limit", "stop", reply("May I?", "f"), 2)] * SEND_BACKS,
            ("send-back after the limit", "stop", reply("May I?", "f"), 0),
        ]
        env = {k: v for k, v in os.environ.items() if k != DRY}
        kinds = []
        for name, mode, payload, want in cases:
            run = subprocess.run([sys.executable, "-I", "-B", GUARD, mode, "--home", home], env=env, text=True,
                                 input=payload if isinstance(payload, str) else json.dumps(payload),
                                 capture_output=True, timeout=60)
            path = Path(home, "failures.jsonl")
            now = [json.loads(x)["kind"] for x in path.read_text().splitlines()] if path.exists() else []
            new, kinds = now[len(kinds):], now
            logged = len(new) == (1 if want == 2 or name == "send-back after the limit" else 0)
            # A guard-error here means a reused check did not import.
            broken = "guard-error" in new and name != "garbage input"
            if run.returncode != want or (want == 2) != run.stderr.startswith("BOT GUARD: ") or not logged or broken:
                print(f"self-test failed: {name}: exit {run.returncode} (want {want}), logged {new}, "
                      f"{run.stderr.strip()}")
                return 1
        if kinds[-1] != "asked-owner-escaped":
            print("self-test failed: the escape was not logged")
            return 1
    print("self-test passed")
    return 0


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    parser.add_argument("mode", choices=("pre", "stop", "selftest"))
    parser.add_argument("--home", help="the bot's folder; selftest makes its own")
    args = parser.parse_args(argv)  # a bad command line exits 2, which also refuses
    if args.mode == "selftest":
        return selftest()
    if not args.home:
        parser.error("--home is required")
    try:
        raw = sys.stdin.buffer.read().decode("utf-8")
    except Exception:
        raw = ""
    return pre(args.home, raw) if args.mode == "pre" else stop(args.home, raw)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
