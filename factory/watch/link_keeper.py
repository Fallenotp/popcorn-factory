"""Expose the installed window helper at the path used by keeper.py."""

import sys
from pathlib import Path


def install(directory: Path, target: Path) -> None:
    if (
        target.name != "slack_window.py"
        or target.resolve(strict=True) != target
        or not target.is_file()
        or directory.resolve(strict=True) != directory
        or not (directory / "keeper.py").is_file()
    ):
        raise ValueError("unexpected keeper or window location")
    sibling = directory / target.name
    if sibling.is_symlink() and sibling.readlink() == target:
        return
    sibling.symlink_to(target)


if __name__ == "__main__":
    install(*map(Path, sys.argv[1:]))
