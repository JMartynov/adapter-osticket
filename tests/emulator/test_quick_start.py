"""The quick start: seed, open and write a note through the MCP server, start again."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from emulated import CORE_FIXTURES
from mcp import Client
from saf_core.config import load_config
from saf_mcp_server.auth import load_mcp_section
from saf_mcp_server.server import build_backend, build_server
from saf_testkit import steps

from saf_adapter_osticket.emulator.__main__ import main

FILES = [
    *("--fixtures", str(CORE_FIXTURES / "generic_suite_v1.jsonl")),
    *("--knowledge", str(CORE_FIXTURES / "generic_knowledge_v1.jsonl")),
]


def seed(folder: Path, *more: str) -> int:
    return main(["seed", "--dir", str(folder), *FILES, *more])


def ask(folder: Path, *calls: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """A server of its own, as after a restart."""

    async def run() -> list[dict[str, Any]]:
        config = load_config(folder / "saf.yaml")
        backend = build_backend(config, load_mcp_section(config))
        found = []
        async with Client(build_server(backend)) as client:
            for step, given in calls:
                result = await client.call_tool(*steps.request(step, given))
                assert not result.is_error, result.content
                found.append(steps.answer(step, result.structured_content or {}))
        await backend.adapter.aclose()  # type: ignore[attr-defined]
        return found

    return asyncio.run(run())


def test_claude_can_work_with_the_seeded_tickets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "demo"
    assert seed(folder) == 0
    shown = capsys.readouterr().out
    assert "gen_01_clean_connection" in shown
    seen, found = ask(
        folder,
        ("read_ticket:messages", {"ticket_id": "1"}),
        ("search_knowledge", {"query": "cannot connect firewall"}),
    )
    assert seen["status_name"] == "Open" and found["results"]
    note = {"ticket_id": "1", "correlation_id": seen["correlation_id"], "text": "Seen."}
    (written,) = ask(folder, ("write_note:note", note))
    assert written["status"] == "WRITTEN"
    (again,) = ask(folder, ("write_note:note", note))
    assert again["note_id"] == written["note_id"] and again["already_existed"]
    assert main(["list", "--dir", str(folder)]) == 0
    assert capsys.readouterr().out == shown


def test_only_its_own_folder_is_changed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "saf.yaml").write_text("mine", encoding="utf-8")
    assert seed(mine, "--reset") == 2
    assert (mine / "saf.yaml").read_text("utf-8") == "mine"
    demo = tmp_path / "demo"
    assert main(["list", "--dir", str(demo)]) == 2
    assert (seed(demo), seed(demo), seed(demo, "--reset")) == (0, 2, 0)
    assert "seed --reset" in capsys.readouterr().err
