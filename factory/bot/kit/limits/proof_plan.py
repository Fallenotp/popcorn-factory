"""Describe planned test commands without executing them."""

import json
import re
import shlex
import sys


def names_and_options(words, valued):
    names = []
    options = {}
    it = iter(words)
    for word in it:
        if word in valued:
            value = next(it, None)
            if value is None:
                return None, None
            options[word] = value
        elif not word.startswith("-"):
            names.append(word)
    return names, options


def test_names(command):
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if not words:
        return None
    executable = words[0].rsplit("/", 1)[-1]
    args = words[1:]
    if executable == "pytest":
        module = "pytest"
    elif executable.startswith("python"):
        i = 0
        while i < len(args) and args[i].startswith("-"):
            option = args[i]
            if option == "-m":
                break
            if option == "-c" or option.startswith("-c"):
                return None
            i += 2 if option in ("-X", "-W") else 1
        if i >= len(args):
            return None
        if args[i] == "-m":
            if i + 1 >= len(args):
                return None
            module, args = args[i + 1], args[i + 2:]
        else:
            path = args[i].rsplit("/", 1)[-1]
            if path.endswith(".py") and (path.startswith("test") or path.endswith("_test.py")):
                return args[i]
            return None
    else:
        return None
    if module == "pytest":
        names, _ = names_and_options(args, ("-k", "-m", "-p", "-c", "-o"))
        return None if names is None else ", ".join(names) or "every test pytest finds"
    if module != "unittest":
        return None
    discover = args[:1] == ["discover"]
    names, options = names_and_options(args[1:] if discover else args, ("-k", "-s", "-p", "-t"))
    if names is None:
        return None
    if discover:
        folder = options.get("-s", names[0] if names else ".")
        pattern = options.get("-p", names[1] if len(names) > 1 else "test*.py")
        return f"{pattern} in {folder}"
    return ", ".join(names) or "test*.py in ."


def clean(line):
    line = line.replace("'", "’").replace('"', "”")
    line = re.sub(r"-{2,}", "-", line)
    line = re.sub(r"\.{3,}", "…", line)
    return "".join(char if char.isprintable() else " " for char in line)


def main(args):
    if len(args) != 1 or args[0].startswith("-"):
        print("Expected one TASKS file.", file=sys.stderr)
        return 2
    try:
        with open(args[0], encoding="utf-8") as source:
            rows = json.load(source)
        if isinstance(rows, dict):
            rows = rows.get("tasks")
        if not isinstance(rows, list) or not rows:
            raise ValueError
        if any(not isinstance(row, dict) or not isinstance(row.get("id"), str)
               or not row["id"] or not isinstance(row.get("done", ""), str) for row in rows):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        print("Cannot read a valid nonempty task list.", file=sys.stderr)
        return 2
    missing = False
    for row in rows:
        names = test_names(row.get("done", ""))
        missing |= names is None
        print(clean(f"{row['id']}: {names if names is not None else 'NO TEST'}"))
    print(f"Tasks: {len(rows)}")
    return 3 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
