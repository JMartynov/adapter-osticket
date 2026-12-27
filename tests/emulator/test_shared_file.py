"""Several emulators on one file, as in real use: the MCP server prepares, the approver's command
sends (core #117)."""

from __future__ import annotations

import asyncio
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from saf_adapter_osticket.config import EmulatorSettings
from saf_adapter_osticket.emulator.model import HelpDesk
from saf_adapter_osticket.emulator.server import BridgeEmulator

NOTES = 60
#: Writes notes as fast as it can; prints how many were answered as stored.
WRITER = """
import asyncio, sys
from test_shared_file import NOTES, note, opened

async def run(name):
    emulator = opened(sys.argv[1])
    async with emulator.http() as http:
        given = [note(f"{name}-{i}") for i in range(NOTES)]
        answers = [await http.post("tickets/1/notes", json=body) for body in given]
    print(sum(a.status_code == 201 for a in answers))

asyncio.run(run(sys.argv[2]))
"""


def opened(path: str | Path, **more: Any) -> BridgeEmulator:
    return BridgeEmulator(EmulatorSettings.model_validate({"data_db": path, **more}))


def note(name: str) -> dict[str, Any]:
    return {"body": name, "correlation_id": f"note-{name}", "expected_version": None}


def notes(path: Path) -> list[str]:
    """The first line of every note in the file."""
    return [entry["value"].split("\n")[0] for entry in opened(path).desk.store.all("entry")]


def ask(emulator: BridgeEmulator, method: str, path: str, **given: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        async with emulator.http() as http:
            return await http.request(method, path, **given)

    return asyncio.run(run())


def write(emulator: BridgeEmulator, name: str) -> httpx.Response:
    return ask(emulator, "POST", "tickets/1/notes", json=note(name))


def swept(emulator: BridgeEmulator, cursor: str | None = None) -> tuple[list[int], str]:
    found = ask(emulator, "GET", "changes", params={"cursor": cursor} if cursor else {}).json()
    return [int(item["ticket_id"]) for item in found["items"]], found["next_cursor"]


@pytest.fixture
def path(tmp_path: Path) -> Path:
    """A file with two tickets."""
    desk = HelpDesk(path=tmp_path / "osticket.sqlite")
    customer = desk.add_user("a@run00001.example.test", "Synthetic A", None, None)
    for subject in ("first", "second"):
        desk.add_ticket(customer, subject, "2026-12-20T08:00:00Z")
    desk.store.close()
    return tmp_path / "osticket.sqlite"


def message(emulator: BridgeEmulator, ticket_id: int) -> None:
    ticket = emulator.desk.store.rows["ticket"][ticket_id]
    emulator.desk.customer_message(ticket, "One more thing.", ticket["user_id"])


def test_a_sweep_misses_no_ticket_that_another_process_changed(path: Path) -> None:
    a, b = opened(path), opened(path)
    message(b, 1)
    assert ask(a, "GET", "health").status_code == 200
    third = opened(path)
    _, cursor = swept(third)
    for ticket_id in (2, 2, 1):  # each sweep repeats one change of the last one
        message(a, ticket_id)
        found, cursor = swept(third, cursor)
        assert ticket_id in found


def test_a_new_department_survives_what_another_process_wrote(path: Path) -> None:
    a, b = opened(path), opened(path)
    message(b, 1)
    ask(a, "GET", "health")
    number = a.desk.department("Night shift")
    kept = opened(path).desk.directory["departments"]
    assert [row["name"] for row in kept if row["id"] == number] == ["Night shift"]


def test_two_processes_that_open_a_new_file_share_its_secret(tmp_path: Path) -> None:
    first = HelpDesk(path=tmp_path / "new.sqlite")
    assert HelpDesk(path=tmp_path / "new.sqlite").setup["salt"] == first.setup["salt"]


def test_two_writing_processes_lose_nothing(path: Path) -> None:
    command = [sys.executable, "-c", WRITER, str(path)]
    writers = [
        subprocess.Popen([*command, name], cwd=Path(__file__).parent, stdout=subprocess.PIPE)
        for name in ("a", "b")
    ]
    answered = [int(writer.communicate(timeout=120)[0]) for writer in writers]
    assert answered == [NOTES, NOTES]
    assert sorted(notes(path)) == sorted(f"{name}-{i}" for name in "ab" for i in range(NOTES))


def test_a_timeout_after_the_commit_keeps_the_note(path: Path) -> None:
    emulator = opened(path, faults=["write_timeout_after_commit"])
    with pytest.raises(httpx.TimeoutException):
        write(emulator, "kept")
    assert notes(path) == ["kept"]


def test_an_unexpected_error_leaves_nothing_half_written(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emulator = opened(path)
    with monkeypatch.context() as broken:
        broken.setattr(emulator.desk, "touch", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            write(emulator, "half")
    assert notes(path) == []
    assert write(emulator, "whole").status_code == 201
    assert notes(path) == ["whole"]


def test_a_locked_file_is_answered_as_busy(path: Path) -> None:
    emulator = opened(path)
    emulator.desk.store.wait_at_most(0.05)
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    answer = write(emulator, "late")
    assert (answer.status_code, answer.json()["error_code"]) == (503, "BUSY")
    assert answer.json()["stored"] == "no" and answer.headers["Retry-After"]
    other.execute("ROLLBACK")
    assert write(emulator, "late").status_code == 201
