"""Read Popcorn's job records without changing them."""

import json
import os
import stat
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path


@contextmanager
def directory(path, parent=None, *, follow=False):
    flags = os.O_RDONLY | os.O_DIRECTORY
    fd = os.open(path, flags if follow else flags | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def read_bytes(path, parent):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags, dir_fd=parent)
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode))
        with open(fd, "rb", closefd=False) as stream:
            return stream.read()
    finally:
        os.close(fd)


def read_text(path, parent):
    return read_bytes(path, parent).decode("utf-8")


def require(condition):
    if not condition:
        raise ValueError("invalid job record")


def reject_constant(_):
    raise ValueError("invalid JSON constant")


def parse(text):
    return json.loads(text, parse_constant=reject_constant)


def optional(record, **fields):
    require(isinstance(record, dict))
    for name, kind in fields.items():
        if name in record:
            require(type(record[name]) is kind)


def validate_job(data):
    optional(data, published=dict, ask=dict, runs=list, last=str)
    published = data.get("published", {})
    optional(published, ids=list, repair=dict)
    require(all(isinstance(value, str) for value in published.get("ids", [])))
    optional(data.get("ask", {}), seen=bool)
    for run in data.get("runs", []):
        optional(run, stopped=bool, programs=dict)
        go = run.get("go", False)
        require(go is False or go in ("sending", "sent", "maybe sent"))
        for program in run.get("programs", {}).values():
            optional(program, pid=int, log=str)
            require(program.get("pid", 1) > 0)


def validate_record(record):
    optional(record, at=str, passed=int, tasks=int, refused=int, rule=str,
             reply=str, needs_a_person=list, gate_late=list)
    require("at" in record and datetime.fromisoformat(record["at"]).utcoffset() is not None)
    require(all(record.get(name, 0) >= 0 for name in ("passed", "tasks", "refused")))


def read_lines(path, parent, validate):
    lines = read_bytes(path, parent).split(b"\n")
    records = []
    for index, line in enumerate(lines):
        try:
            text = line.decode("utf-8")
            if not text.strip():
                continue
            record = parse(text)
        except (UnicodeDecodeError, json.JSONDecodeError):
            if index == len(lines) - 1:
                break
            raise
        validate(record)
        records.append(record)
    return records


def keeper_records(job, number):
    try:
        with directory(f"{number}-keeper-state", job) as keeper:
            return read_lines("keeper-log.jsonl", keeper, validate_record)
    except FileNotFoundError:
        return []


def validate_progress(record):
    fields = ("at", "passed", "tasks", "refused")
    require(isinstance(record, dict) and all(name in record for name in fields))
    optional(record, at=str, passed=int, tasks=int, refused=int)
    require(datetime.fromisoformat(record["at"]).utcoffset() is not None)
    require(all(record[name] >= 0 for name in fields[1:]))


def read_run(run, job, root, number):
    result = {"records": keeper_records(job, number),
              "exits": {key: exit_code(program, job, root)
                        for key, program in run.get("programs", {}).items()}}
    try:
        result["progress"] = read_lines(f"{number}-progress.jsonl", job, validate_progress)
    except FileNotFoundError:
        pass
    return result


def absolute_exit_parent(parts, root, stack):
    state = os.fstat(root)
    disk_root = stack.enter_context(directory(parts[0]))
    ancestors = [(disk_root, os.path.samestat(os.fstat(disk_root), state))]
    pending = list(reversed(parts[1:-1]))
    links = 0
    while pending:
        part = pending.pop()
        if part == "..":
            if len(ancestors) > 1:
                ancestors.pop()
            continue
        parent, inside_state = ancestors[-1]
        entry = os.stat(part, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISLNK(entry.st_mode):
            require(not inside_state and links < 40)
            links += 1
            target = Path(os.readlink(part, dir_fd=parent))
            if target.is_absolute():
                ancestors = ancestors[:1]
                pending.extend(reversed(target.parts[1:]))
            else:
                pending.extend(reversed(target.parts))
        else:
            child = stack.enter_context(directory(part, parent))
            ancestors.append((child, inside_state or os.path.samestat(os.fstat(child), state)))
    return ancestors[-1][0]


def read_exit_path(path, job, root):
    parts = Path(path).parts
    with ExitStack() as stack:
        if os.path.isabs(path):
            parent = absolute_exit_parent(parts, root, stack)
        else:
            parent = job
            for part in parts[:-1]:
                parent = stack.enter_context(directory(part, parent))
        return read_text(parts[-1], parent)


def exit_code(program, job, root):
    if "log" not in program:
        return None
    try:
        value = parse(read_exit_path(program["log"] + ".exit", job, root))
    except FileNotFoundError:
        return None
    require(type(value) is int)
    return value


def read_job(job, name, root):
    try:
        text = read_text("job.json", job)
    except FileNotFoundError:
        return None
    data = parse(text)
    validate_job(data)
    runs = [read_run(run, job, root, number)
            for number, run in enumerate(data.get("runs", []), 1)]
    return {"job": name, "damaged": False, "data": data, "runs": runs}


def read_state(state):
    """Return job records sorted by name without following links within STATE."""
    jobs = []
    with directory(state, follow=True) as root:
        with os.scandir(root) as entries:
            names = sorted(entry.name for entry in entries
                           if entry.is_dir(follow_symlinks=False))
        for name in names:
            try:
                with directory(name, root) as job:
                    result = read_job(job, name, root)
            except (OSError, ValueError, RecursionError, OverflowError):
                result = {"job": name, "damaged": True}
            if result is not None:
                jobs.append(result)
    return jobs
