"""State of the emulator: plain dictionaries by type and id, written through to SQLite."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

Row = dict[str, Any]


def _is_locked(exc: sqlite3.Error) -> bool:
    return exc.sqlite_errorcode & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class Locked(Exception):  # noqa: N818 - not an error of the emulator
    """Another process held the file for too long. Nothing was stored."""


class Store:
    """``path=None`` keeps everything in memory only. Several processes may share a file if each
    works inside ``transaction``; outside of one every change is stored at once."""

    def __init__(self, path: Path | None = None) -> None:
        self._db = sqlite3.connect(
            str(path) if path else ":memory:", check_same_thread=False, isolation_level=None
        )
        self._one_at_a_time = threading.Lock()
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS objects"
            " (kind TEXT NOT NULL, id INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY (kind, id))"
        )
        self.rows: defaultdict[str, dict[int, Row]] = defaultdict(dict)
        self._seen = -1
        self.refresh()

    def refresh(self) -> None:
        """Reads the file again if another process has changed it: replies are prepared in one
        process and sent in another. SQLite's number stays the same after our own changes."""
        (version,) = self._db.execute("PRAGMA data_version").fetchone()
        if version == self._seen:
            return
        found = self._db.execute("SELECT kind, id, data FROM objects").fetchall()
        self._seen = version
        self.rows.clear()
        for kind, number, data in found:
            self.rows[kind][number] = json.loads(data)

    @contextmanager
    def transaction(self, *kept: type[Exception]) -> Iterator[None]:
        """Reads what other processes wrote, keeps them out, and stores everything together at the
        end. An exception undoes it all, except one of the types in ``kept``."""
        with self._one_at_a_time:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                self.refresh()
                try:
                    yield
                except kept:
                    self._db.execute("COMMIT")
                    raise
                self._db.execute("COMMIT")
            except BaseException as exc:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                    self._seen = -1  # what is in memory was not stored
                if isinstance(exc, sqlite3.OperationalError) and _is_locked(exc):
                    raise Locked from None
                raise

    def wait_at_most(self, seconds: float) -> None:
        """For another process that holds the file; 5 seconds if nothing is said."""
        self._db.execute(f"PRAGMA busy_timeout = {int(seconds * 1000)}")

    def close(self) -> None:
        self._db.close()

    def next_id(self, kind: str) -> int:
        """Never used again after a deletion, as in osTicket."""
        counter = self.rows["counter"].setdefault(1, {})
        counter[kind] = int(counter.get(kind, 0)) + 1
        self.save("counter", 1)
        return int(counter[kind])

    def add(self, kind: str, row: Row) -> int:
        number = self.next_id(kind)
        self.rows[kind][number] = {**row, "id": number}
        self.save(kind, number)
        return number

    def save(self, kind: str, number: int) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO objects (kind, id, data) VALUES (?, ?, ?)",
            (kind, number, json.dumps(self.rows[kind][number])),
        )

    def delete(self, kind: str, number: int) -> None:
        self.rows[kind].pop(number, None)
        self._db.execute("DELETE FROM objects WHERE kind = ? AND id = ?", (kind, number))

    def all(self, kind: str) -> list[Row]:
        return [self.rows[kind][number] for number in sorted(self.rows[kind])]

    def get(self, kind: str, number: int | None) -> Row | None:
        return None if number is None else self.rows[kind].get(number)
