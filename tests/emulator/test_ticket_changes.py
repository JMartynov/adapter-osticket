"""Core issue #102 from one end to the other: Claude's server proposes, a person approves in another
process, and the ticket in the emulator changes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from saf_core.changes import cli
from saf_core.reliability.cli import main as saf_cli
from saf_core.replies.cli import Console
from test_quick_start import ask, seed

PASS = "FAKE correct horse battery"  # noqa: S105 - test value
WHO = ("--approver", "engineer_1")
NAME = "Test Agent 5"
SWITCH = "tenants:\n  demo:\n    ai_enabled: true\n    ticket_changes_enabled: true\n"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    folder = tmp_path / "demo"
    assert seed(folder) == 0
    path = folder / "saf.yaml"
    config = yaml.safe_load(path.read_text("utf-8"))
    settings = config["adapter"]["settings"]
    settings["apply_fields"] = settings["emulator"]["apply_fields"] = ["status", "staff"]
    config["core"]["kill_switch_file"] = "kill_switch.yaml"
    config["ticket_changes"] = {"enabled": True, "fields": ["status_ref", "assigned_staff_ref"]}
    path.write_text(json.dumps(config), encoding="utf-8")
    (folder / "kill_switch.yaml").write_text(SWITCH, encoding="utf-8")
    return folder


def command(folder: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> tuple[int, list[str]]:
    lines: list[str] = []
    console = Console(
        interactive=lambda: True,
        passphrase=lambda _: PASS,
        write=lines.append,
        ask=lambda _: "",
        columns=lambda: 80,
    )
    monkeypatch.setattr(cli, "Console", lambda: console)
    code = saf_cli(["change", *args, "--config", str(folder / "saf.yaml")])
    return code, lines


def propose(folder: Path, content: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    (seen,) = ask(folder, ("read_ticket:messages", {"ticket_id": "1"}))
    given = {"ticket_id": "1", "correlation_id": seen["correlation_id"], "content": content}
    out, state = ask(
        folder, ("write_note:second_level", given), ("read_ticket:changes", {"ticket_id": "1"})
    )
    return out, state["changes"][0]


def test_propose_approve_and_see_it(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out, change = propose(folder, {"assigned_staff_ref": "5"})
    assert change["state"] == "PREPARED" and change["change_id"] in out["next_step"]
    assert command(folder, monkeypatch, "register", *WHO)[0] == 0
    code, lines = command(folder, monkeypatch, "approve", "--change-id", change["change_id"], *WHO)
    assert code == 0 and json.loads(lines[-1])["state"] == "APPLIED"
    assert NAME in "\n".join(lines[:-1]) and NAME not in lines[-1]
    out, change = propose(folder, {"status_ref": "3"})
    code, lines = command(folder, monkeypatch, "approve", "--change-id", change["change_id"], *WHO)
    lines = "\n".join(lines).splitlines()
    assert code == 0 and "This closes the ticket." in lines
    assert any(line.startswith("NEW name") and line.endswith("| Closed") for line in lines)
    seen, state = ask(
        folder,
        ("read_ticket:messages", {"ticket_id": "1"}),
        ("read_ticket:changes", {"ticket_id": "1"}),
    )
    assert seen["status_name"] == "Closed"
    assert [c["state"] for c in state["changes"]] == ["APPLIED", "APPLIED"]
    stored = b"".join(p.read_bytes() for p in folder.iterdir() if p.is_file())
    assert NAME.encode() not in stored and NAME not in str([out, seen, state])


def test_a_note_after_the_proposal_ends_it(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, change = propose(folder, {"status_ref": "3"})
    (seen,) = ask(folder, ("read_ticket:messages", {"ticket_id": "1"}))
    note = {"ticket_id": "1", "correlation_id": seen["correlation_id"], "text": "Seen."}
    ask(folder, ("write_note:note", note))
    assert command(folder, monkeypatch, "register", *WHO)[0] == 0
    where = ("--change-id", change["change_id"])
    assert command(folder, monkeypatch, "approve", *where, *WHO)[0] == 1
    (seen,) = ask(folder, ("read_ticket:messages", {"ticket_id": "1"}))
    assert seen["status_name"] == "Open"
