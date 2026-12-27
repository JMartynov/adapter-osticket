"""The folder of one case with Claude Code: its settings, the emulator's store and the replies.

A run that is killed hard leaves its folder behind; the next one removes it first.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

from saf_testkit.private_dir import pid_alive

PREFIX = "saf-ot02-"
#: The prefix and what ``tempfile`` adds, nothing else.
NAME = re.compile(re.escape(PREFIX) + r"[a-z0-9_]{8}")
OWNER = "owner.pid"


def _owner(folder: Path) -> int | None:
    try:
        return int((folder / OWNER).read_text("ascii"))
    except (OSError, ValueError):
        return None


def remove_old(root: Path, alive: Callable[[int], bool] = pid_alive) -> list[Path]:
    """Removes the folders whose run is gone. Without a readable owner nobody can tell, so such a
    folder stays."""
    removed = []
    for folder in root.glob(f"{PREFIX}*"):
        ours = NAME.fullmatch(folder.name) and folder.is_dir() and not folder.is_symlink()
        owner = _owner(folder) if ours else None
        if owner is not None and not alive(owner):
            shutil.rmtree(folder, ignore_errors=True)
            removed.append(folder)
    return removed


@contextlib.contextmanager
def work_folder(root: Path | None = None) -> Iterator[Path]:
    base = root or Path(tempfile.gettempdir())
    remove_old(base)
    with tempfile.TemporaryDirectory(prefix=PREFIX, dir=base) as name:
        folder = Path(name)
        (folder / OWNER).write_text(str(os.getpid()), "ascii")
        yield folder
