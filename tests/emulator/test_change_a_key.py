"""Core #262: part B of the core's practice sheet (docs/runbook-practice.md), change a key.

The emulator plays the bridge behind a local web server. Live mode, configuration file, environment
variable, MCP server and database are the real ones; a "restart" is a new server object on the same
database.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import secrets
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from emulated import Wired, wire
from mcp import Client
from saf_core.config import load_config
from saf_core.reliability import cli
from saf_mcp_server.auth import load_mcp_section
from saf_mcp_server.server import build_backend, build_server
from saf_testkit import steps

VARIABLE = "OSTICKET_READING_KEY"


@pytest.fixture
def helpdesk() -> Iterator[tuple[Wired, str]]:
    desk = wire()

    class Handler(BaseHTTPRequestHandler):
        def _pass_on(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"] or 0))
            url = f"http://127.0.0.1{self.path}"
            request = httpx.Request(self.command, url, headers=dict(self.headers), content=body)
            answer = desk.emulator.handle(request)
            self.send_response(answer.status_code)
            for name, value in answer.headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(answer.content)

        do_GET = do_POST = _pass_on  # noqa: N815 - names fixed by http.server

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield desk, f"http://127.0.0.1:{server.server_port}/api/ai-bridge/v1"
    server.shutdown()
    server.server_close()


def configure(folder: Path, url: str) -> Path:
    data = {
        "adapter": {"plugin": "osticket", "settings": {"mode": "live", "bridge_url": url}},
        "core": {"knowledge_visibility": "internal"},
        "mcp": {
            "tenant_id": "TENANT",
            "staff_ref": "staff_1",
            "database": "saf_mcp.sqlite",
            "support_chat": {},
        },
    }
    path = folder / "saf.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def ask(config_file: Path, step: str, given: dict[str, Any]) -> tuple[bool, Any]:
    """A server of its own, as after a restart: refused or not, and the answer."""

    async def run() -> tuple[bool, Any]:
        config = load_config(config_file)
        backend = build_backend(config, load_mcp_section(config))
        async with Client(build_server(backend)) as client:
            result = await client.call_tool(*steps.request(step, given))
        await backend.adapter.aclose()
        if result.is_error:
            return True, str(result.content)
        return False, steps.answer(step, result.structured_content or {})

    return asyncio.run(run())


def works(config_file: Path, step: str, given: dict[str, Any]) -> Any:
    failed, answer = ask(config_file, step, given)
    assert not failed, answer
    return answer


def audit_report(database: Path) -> str:
    """What ``saf-cli audit verify`` prints."""
    with contextlib.redirect_stdout(io.StringIO()) as printed:
        cli.main(["audit", "verify", "--tenant", "TENANT", "--db", str(database)])
    return printed.getvalue()


def test_a_key_is_changed_and_nothing_is_lost(
    helpdesk: tuple[Wired, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    desk, url = helpdesk
    config, ticket = configure(tmp_path, url), {"ticket_id": desk.ticket}
    keys = desk.emulator.keys
    old, new = keys["reading"], secrets.token_urlsafe(48)
    monkeypatch.setenv(VARIABLE, old)
    seen = works(config, "read_ticket:messages", ticket)
    note = {**ticket, "correlation_id": seen["correlation_id"], "text": "Seen."}
    written = works(config, "write_note:note", note)
    assert written["status"] == "WRITTEN"

    keys["reading_next"] = new  # step 1: the bridge's field for the successor
    monkeypatch.setenv(VARIABLE, new)  # step 2: in the place of the old one, restart
    works(config, "read_ticket:messages", ticket)
    keys["reading"] = keys.pop("reading_next")  # step 3: entered again, the second field emptied
    works(config, "read_ticket:messages", ticket)  # step 4

    again = works(config, "write_note:note", note)
    assert (again["already_existed"], again["note_id"]) == (True, written["note_id"])

    # Without the local record of the note: it is found at the helpdesk, with the new key.
    for file in tmp_path.glob("saf_mcp.sqlite*"):
        file.rename(tmp_path / f"lost-{file.name}")
    found = works(config, "write_note:note", note)
    assert (found["already_existed"], found["note_id"]) == (True, written["note_id"])

    monkeypatch.setenv(VARIABLE, old)
    failed, refusal = ask(config, "read_ticket:messages", ticket)
    assert failed and "AuthError" in refusal
    assert list(desk.emulator.notes_stored.values()) == [1]

    output = audit_report(tmp_path / "lost-saf_mcp.sqlite")
    report = json.loads(output)
    assert report["ok"] and report["entries"]
    said = caplog.text + output + refusal
    assert "status=401" in said and old not in said and new not in said


def test_the_successor_has_the_rights_of_its_kind(wired: Wired) -> None:
    keys = wired.emulator.keys
    keys["action_next"] = secrets.token_urlsafe(48)

    async def status(key: str, path: str) -> int:
        async with wired.emulator.http(key) as http:
            return (await http.get(path)).status_code

    assert asyncio.run(status("action_next", "/health")) == 200
    assert asyncio.run(status("action_next", f"/tickets/{wired.ticket}")) == 403
