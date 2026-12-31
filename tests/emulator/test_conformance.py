"""The core's Conformance Suite, strict, for each osTicket version, with everything
switched off as after installation and with everything switched on."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from emulated import ALL_FIELDS, FILE, VERSIONS, file
from saf_adapter_sdk import MetadataPatch, TicketSystemAdapter
from saf_adapter_sdk.conformance import (
    CHECK_IDS,
    ConformanceTarget,
    StoredNote,
    run_check,
    run_conformance,
)
from saf_adapter_sdk.conformance_api13 import SearchExample

from saf_adapter_osticket.adapter import OsTicketAdapter, create_adapter
from saf_adapter_osticket.connection import EmulatorTransport
from saf_adapter_osticket.emulator.model import now, stamp
from saf_adapter_osticket.emulator.requests import SeedFile

ON: dict[str, Any] = {
    "emulator": {"apply_fields": ALL_FIELDS, "customer_replies": True, "hold_field": True},
    "apply_fields": ALL_FIELDS,
    "customer_replies": {"test_recipients": ["1"]},
    "attachment_downloads_enabled": True,
}


#: In the other department; its text is that of the example ticket.
HIDDEN = 4


def write_suite(path: Path) -> Path:
    def case(key: str, thread: int, contact: str = "contact_a") -> dict[str, Any]:
        entries = [
            {"kind": k, "body": f"Synthetic line {n}. " * 40, "offset_hours": -2 + n / 100}
            for n in range(thread)
            for k in ("client" if n % 2 else "staff",)
        ]
        ticket: dict[str, Any] = {
            "subject": f"Case {key}",
            "body": "It does not start.",
            "priority": "MEDIUM",
        }
        ticket |= {"channel": "email", "created_offset_hours": -3}
        return {
            "case_id": key,
            "contact_ref": contact,
            "organization_ref": "company_a",
            "ticket": ticket,
            "thread": entries,
        }

    rows = [case("one", 1), case("two", 1), case("large", 150), case("other", 0, "contact_b")]
    rows.append(case("over the limit", 200, "contact_b"))  # 201 messages with the ticket's own text
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return path


def write_articles(path: Path) -> Path:
    rows = [
        {"id": "a", "title": "Public", "body": "Text", "visibility": "public"},
        {"id": "b", "title": "Internal", "body": "Text", "visibility": "internal"},
        {"id": "c", "title": "Old", "body": "Text", "visibility": "public", "status": "deprecated"},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return path


def _emulator_of(adapter: TicketSystemAdapter) -> Any:
    assert isinstance(adapter, OsTicketAdapter)
    transport = adapter.bridge.reading._http._transport
    assert isinstance(transport, EmulatorTransport)
    return transport.handler.__self__  # type: ignore[union-attr]


def factory(config: Mapping[str, Any]) -> TicketSystemAdapter:
    given = dict(config)
    page = given.pop("changes_page", None)
    adapter = create_adapter(given)
    if page is not None:
        adapter.changes_page = page
    desk = _emulator_of(adapter).desk
    rows = desk.store.rows["ticket"]
    rows[HIDDEN]["department_id"] = 2
    desk.touch(rows[1], stamp(now() + timedelta(hours=1)))  # as when a colleague opened it
    entry = next(e for e in desk.store.all("entry") if e["ticket_id"] == 1)
    entry["files"] = [desk.add_file(SeedFile.model_validate(file()))]
    return adapter


async def stored_note(adapter: TicketSystemAdapter, ticket_id: str, note_id: str) -> StoredNote:
    async with _emulator_of(adapter).http("test") as http:
        answer = (await http.get(f"/__test__/entries/{note_id}/stored")).json()
    return StoredNote(answer["shown_value"], answer["shown_as"])


def target(tmp_path: Path, version: str, on: bool) -> ConformanceTarget:
    suite, articles = write_suite(tmp_path / "s.jsonl"), write_articles(tmp_path / "k.jsonl")
    config: dict[str, Any] = dict(ON) if on else {}
    base = {"data_file": suite, "knowledge_file": articles, "osticket_version": version}
    config["emulator"] = {**config.get("emulator", {}), **base}
    config["max_messages"] = 200
    config["department_scopes"] = {"1": "support", "2": "sales"}
    # The connector's own limit would let the suite wait; test_client.py covers it.
    config["rate_limit"] = {
        "requests_per_window": 10_000,
        "window_sec": 1,
        "max_concurrent_requests": 3,
    }

    def fault(name: str) -> dict[str, Any]:
        return {**config, "emulator": {**config["emulator"], "faults": [name]}}

    change = MetadataPatch(status_ref="3", priority_ref="3", group_ref="2")
    return ConformanceTarget(
        factory=factory,
        config=config,
        ticket_id="1",
        plugin_name="osticket",
        fault_config=fault,
        large_ticket_id="3",
        incomplete_ticket_id="5",
        reply_ticket_id="2" if on else None,
        stored_note=stored_note,
        attachment=("1", FILE) if on else None,
        metadata_change=change if on else None,
        same_customer_ticket_id="2",
        search=SearchExample(("support",), "start", "1", str(HIDDEN)),
        not_sent_config=fault("write_not_sent"),
        changes_config={**config, "changes_page": 2},
    )


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("check_id", CHECK_IDS)
def test_conformance(check_id: str, version: str, on: bool, tmp_path: Path) -> None:
    result = asyncio.run(run_check(check_id, target(tmp_path, version, on)))
    assert (result.status, result.detail) == ("passed", "")


def test_report(tmp_path: Path) -> None:
    path = Path(os.environ.get("SAF_CONFORMANCE_REPORT") or tmp_path / "report.json")
    report = asyncio.run(run_conformance(target(tmp_path, "1.18.5", True), path))
    assert report.compliant, report.to_json()
