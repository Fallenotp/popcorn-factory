#!/usr/bin/env python3
"""Adapt the bot guard to the Popcorn door and writable plan files."""

import importlib.util
import json
import os
import re
import shlex
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent


def main(argv):
    config = json.loads((HERE / "kit.json").read_text())
    path = (HERE / config["bot_guard"]).resolve(strict=True)
    spec = importlib.util.spec_from_file_location("bot_guard", path)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    guard.GUARD = str(HERE / "popcorn_guard.py")
    guard.DOOR = str(HERE / "popcorn_door.py")

    planning = os.environ.get("POPCORN_PLANNING", "").split()  # set by the runner: all a planning turn may write

    def own_files(home, inputs):
        filename = inputs.get("file_path")
        if planning and isinstance(filename, str):
            path, base = Path(filename).resolve(), Path(home).resolve()
            for part in planning:
                if path == base / part or (part.endswith("/**") and base / part[:-3] in path.parents):
                    return None
            return "a planning turn may only write the map and the plan of its own job"
        if isinstance(filename, str) and Path(filename).is_absolute():
            base = Path(home).resolve()
            path = Path(filename)
            try:
                relative = path.relative_to(home)
                if ".." not in relative.parts and relative.parts:
                    first = relative.parts[0]
                    if first == "plans" and path.resolve().is_relative_to(base / "plans") and path.resolve() != base / "plans":
                        return None
                    if first in ("MEMORY.md", "goals", "memory") and guard.own_notes(home, inputs) is None:
                        return None
            except ValueError:
                pass
        return "you may only write plan files, MEMORY.md, goals/ and memory/ in your own folder"

    def refuse(home, kind, tool, detail, message):
        return original_refuse(home, kind, tool, detail, message.replace("Noodle", "the Popcorn door"))

    def door_command(home, inputs):
        if reason := guard.door_only(home, inputs):
            return reason
        args = shlex.split(inputs["command"])[4:]
        if planning and args[:1] not in (["status"], ["check"]):
            return "a planning turn may only use the Popcorn door for status and check"
        if args[:1] == ["video"]:
            if len(args) == 3 and args[1] == "--job" and re.fullmatch(r"[a-z]+(?:-[a-z]+){1,5}", args[2]):
                return None
            return "use the Popcorn door video --job JOB"
        if args[:1] == ["resume"] and len(args) != 1:
            return "use the Popcorn door resume without arguments"
        if args[:1] == ["wait"]:
            if (len(args) in (3, 5) and args[1] == "--job"
                    and re.fullmatch(r"[a-z]+(?:-[a-z]+){1,5}", args[2])):
                if len(args) == 3 or (args[3] == "--minutes" and re.fullmatch(r"[0-9]{1,3}", args[4])
                                      and 1 <= int(args[4]) <= 240):
                    return None
            return "use the Popcorn door wait --job JOB [--minutes N] with 1 to 240 minutes"
        return None

    original_refuse = guard.refuse
    guard.refuse = refuse
    guard.go_between = lambda home, why: f"{why.replace('Noodle', 'Popcorn')}. Use the Popcorn door: {guard.door_line(home, 'status')}"
    guard.TOOLS.update(Write=own_files, Edit=own_files, Bash=door_command)
    guard.TOOLS.pop("Skill", None)
    if planning:
        guard.TOOLS["WebSearch"] = guard.allow
    return guard.main(argv)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (Exception, KeyboardInterrupt):
        print("BOT GUARD: the Popcorn door guard could not check this call", file=sys.stderr)
        sys.exit(2)
