"""Read the private settings shared by the keeper and its window sender."""

import fcntl
import json
import os
import re
import secrets
import signal
import stat
from contextlib import contextmanager
from pathlib import Path


SETTINGS_ENV = "POPCORN_HELPER_SETTINGS"
LOCK_MODE = 0o710
CODE_LETTERS = "ACDEFHJKMNPQRTUVWXY"
CODE_DIGITS = "3479"


def load_settings(file=None):
    file = file if file is not None else os.environ.get(SETTINGS_ENV)
    try:
        settings = json.loads(Path(file).read_text(encoding="utf-8")) if file else None
    except (OSError, ValueError):
        settings = None
    if not isinstance(settings, dict):
        raise ValueError(f"--settings or {SETTINGS_ENV} must name a readable JSON settings file")
    for key in ("sender_name", "dot_name", "lock_dir"):
        value = settings.get(key)
        if not isinstance(value, str) or not value or value != value.strip() or "\0" in value:
            raise ValueError(f"settings missing a valid {key}")
        if key == "lock_dir" and not Path(value).is_absolute():
            raise ValueError("settings lock_dir must be an absolute path")
    return file, settings


def new_reply_code(used: set[str]) -> str:
    while True:
        code = "".join(secrets.choice(CODE_LETTERS + CODE_DIGITS) for _ in range(6))
        if code not in used and any(c.isdigit() for c in code) and any(c.isalpha() for c in code):
            return code


def reply_code_pattern(code: str) -> re.Pattern[str]:
    # [^\W_] matches a letter or digit, including those outside ASCII.
    return re.compile(rf"\AKEEPER\b[^\r\n]*(?<![^\W_])(?i:{re.escape(code)})(?![^\W_])")


def _folder_mode(path: Path) -> int:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(path)
    return stat.S_IMODE(info.st_mode)


@contextmanager
def dot_lock(path):
    """Yield the inherited flock descriptor, or None when the shared folder is busy."""
    sidecar = path.with_name(path.name + ".popcorn")
    fd = os.open(sidecar, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("lock side file is not a regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
            return
        if os.fstat(fd).st_size:
            os.ftruncate(fd, 0)  # Clear any record left by an older sender.

        owned = False
        try:
            signals = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
            try:
                umask = os.umask(0o777)
                os.umask(umask)
                if umask & LOCK_MODE or (0o777 & ~umask) == LOCK_MODE:
                    raise OSError("umask does not preserve a distinct Popcorn lock mode")
                while True:
                    try:
                        path.mkdir(mode=LOCK_MODE)
                    except FileExistsError:
                        try:
                            mode = _folder_mode(path)
                        except FileNotFoundError:
                            break  # An outside sender just finished.
                        if mode != LOCK_MODE:
                            break
                        path.rmdir()
                    else:
                        owned = True
                        if _folder_mode(path) != LOCK_MODE:
                            raise OSError("lock folder did not keep the Popcorn lock mode")
                        break
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            yield fd if owned else None
        finally:
            if owned and _folder_mode(path) == LOCK_MODE:
                path.rmdir()
    finally:
        # Closing leaves the flock held by any child that still has the descriptor.
        os.close(fd)
