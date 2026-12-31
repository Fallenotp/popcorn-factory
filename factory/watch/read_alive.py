"""Read and validate one snapshot of the tester's sign of life."""

import errno
import json
import os
import stat
from datetime import datetime

_MAX_BYTES = 100_000


def _read_bytes(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError as exc:
        raise ValueError("it is missing") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("it is not a regular file") from exc
        raise ValueError("it cannot be opened") from exc
    except ValueError as exc:
        raise ValueError("it cannot be opened") from exc

    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("it is not a regular file")
        if info.st_size > _MAX_BYTES:
            raise ValueError("it is over 100,000 bytes")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(_MAX_BYTES + 1)
    except OSError as exc:
        raise ValueError("it cannot be opened") from exc
    finally:
        os.close(fd)

    if len(data) > _MAX_BYTES:
        raise ValueError("it is over 100,000 bytes")
    return data


def _reject_constant(_value):
    raise ValueError("it is not JSON")


def _zoned_time(value, reason):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(reason) from exc
    if parsed.tzinfo is None:
        raise ValueError(reason)
    return parsed


def read_alive(path):
    """Return the checked time and projects, or raise ValueError with a reason."""
    data = _read_bytes(path)
    try:
        snapshot = json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError("it is not JSON") from exc
    if not isinstance(snapshot, dict):
        raise ValueError("it is not a JSON object")
    time = _zoned_time(snapshot.get("time"), "its time is missing or has no zone")
    projects = snapshot.get("projects")
    if not isinstance(projects, dict):
        raise ValueError("its projects are not an object")

    checked = {}
    missing = object()
    for name, project in projects.items():
        if not isinstance(project, dict):
            raise ValueError("a project is not an object")
        look = project.get("last_good_look", missing)
        if look is not None:
            look = _zoned_time(look, "a last good look is not a time with a zone")
        count = project.get("waiting_parts")
        if type(count) is not int or count < 0:
            raise ValueError("a waiting parts number is not a whole number of 0 or more")
        error = project.get("last_error", missing)
        if error is not None and not isinstance(error, str):
            raise ValueError("a last error is not a text")
        checked[name] = {"last_good_look": look, "waiting_parts": count, "last_error": error}
    return {"time": time, "projects": checked}
