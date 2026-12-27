"""The emulator speaks the contract: every request the connector makes and every answer it gets
fits ``openapi.yaml`` of osticket-ai-bridge, in all versions. Skipped without that checkout."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jsonschema
import pytest
import yaml
from emulated import (
    ALL_FIELDS,
    BRIDGE_DOCS,
    RUN,
    VERSIONS,
    Wired,
    file,
    need_bridge_docs,
    seed_ticket,
    wire,
)
from saf_adapter_sdk import AdapterError, MetadataChangeRequest, MetadataPatch, ReplyRequest

from saf_adapter_osticket.emulator import text as texts
from saf_adapter_osticket.emulator.server import BASE_URL, ROOTS, BridgeEmulator

need_bridge_docs()
SPECS = [
    yaml.safe_load((BRIDGE_DOCS / name).read_text("utf-8"))
    for name in ("openapi.yaml", "openapi-test.yaml")
]


class Checked:
    """Hands requests to the emulator and compares both directions with the documents."""

    def __init__(self) -> None:
        self.seen: set[tuple[str, int]] = set()
        self.problems: list[str] = []

    def client(self, emulator: BridgeEmulator, key: str) -> httpx.AsyncClient:
        def handle(request: httpx.Request) -> httpx.Response:
            answer = emulator.handle(request)
            self._compare(request, answer)
            return answer

        return httpx.AsyncClient(
            transport=httpx.MockTransport(handle),
            base_url=BASE_URL,
            headers={"X-API-Key": emulator.keys[key]},
        )

    def _compare(self, request: httpx.Request, answer: httpx.Response) -> None:
        path = request.url.path[len(ROOTS[0]) :]
        spec, name, operation = self._operation(request.method, path)
        self.seen.add((name, answer.status_code))
        if answer.status_code >= 400:
            pass  # a refused request may be wrong
        elif request.method == "GET":
            self._parameters(spec, name, operation, dict(request.url.params))
        elif request.content:
            body = operation["requestBody"]["content"]["application/json"]["schema"]
            self._fits(spec, body, json.loads(request.content), f"{name} request")
        assert str(answer.status_code) in operation["responses"], f"{name} {answer.status_code}"
        described = operation["responses"][str(answer.status_code)]
        if "$ref" in described:
            described = spec["components"]["responses"][described["$ref"].rsplit("/", 1)[1]]
        content = described["content"]
        if "application/json" in content:
            schema = content["application/json"]["schema"]
            self._fits(spec, schema, answer.json(), f"{name} {answer.status_code}")

    @staticmethod
    def _operation(method: str, path: str) -> tuple[Any, str, Any]:
        for spec in SPECS:
            for pattern, item in spec["paths"].items():
                if re.fullmatch(re.sub(r"\{\w+\}", "[^/]+", pattern), path):
                    return spec, f"{method} {pattern}", item[method.lower()]
        raise AssertionError(f"not in the contract: {method} {path}")

    def _parameters(self, spec: Any, name: str, operation: Any, given: dict[str, str]) -> None:
        known = {p["name"]: p["schema"] for p in operation.get("parameters", [])}
        for parameter, text in given.items():
            assert parameter in known, f"{name}: unknown parameter {parameter}"
            schema = known[parameter]
            number = schema.get("type") == "integer" or schema.get("$ref", "").endswith("/Id")
            self._fits(spec, schema, int(text) if number else text, f"{name} ?{parameter}")

    def _fits(self, spec: Any, schema: Any, value: Any, where: str) -> None:
        checker = jsonschema.Draft202012Validator({**spec, **schema})
        self.problems += [f"{where}: {e.message[:200]}" for e in checker.iter_errors(value)]


def _later() -> datetime:
    return datetime.now(UTC) + timedelta(minutes=5)


async def _everything(w: Wired) -> None:
    a, ticket = w.adapter, w.ticket
    second = w.add("second", field_files={"screenshot": [file("a.txt")]}, staff_id=5, team_id=1)
    await a.get_capabilities()
    await a.pull_changes((await a.pull_changes(None)).next_cursor)
    bundle = await a.get_ticket_bundle(second)
    assert bundle.number is not None
    await a.find_ticket_id(bundle.number)
    await a.list_customer_tickets(ticket)
    await a.list_templates()
    await a.list_knowledge()
    await a.list_directory_and_acl()
    stream = await a.download_attachment_stream(bundle.attachments[0].attachment_id)
    assert stream is not None
    assert len(b"".join([part async for part in stream])) == bundle.attachments[0].size_bytes
    note = await a.add_internal_note(ticket, "Checked <host> & port", "saf-check-0001")
    await a.add_internal_note(ticket, "Checked <host> & port", "saf-check-0001")
    await a.get_ticket_bundle(ticket)
    context = await a.get_reply_context(ticket, [str(note.note_id)])
    request = ReplyRequest(
        ticket_id=ticket,
        thread_ref=context.thread_ref,
        recipient_ref=context.recipient_ref,
        text="Please try again.",
        after_message_ref=context.after_message_ref,
        expected_version=context.version_token,
        expected_context=context.context_token,
        correlation_id="saf-check-0002",
        not_after=_later(),
        own_notes=(str(note.note_id),),
    )
    await a.find_customer_reply(request.lookup())
    await a.send_customer_reply(request)
    await a.find_customer_reply(request.lookup())
    plan = await a.plan_metadata_change(ticket, MetadataPatch(status_ref="3"))
    change = MetadataChangeRequest(
        ticket_id=ticket,
        changes=plan.changes,
        expected_version=plan.version_token,
        correlation_id="saf-check-0003",
        not_after=_later(),
    )
    await a.apply_metadata_change(change)
    await a.list_audit_events(ticket)
    await a.list_audit_events(ticket, "2026-01-01T00:00:00Z")


async def _finding(client: httpx.AsyncClient) -> None:
    """The connector does not search yet."""
    asked = {"text": "the start", "state": "open"}
    for path, body in (("search", asked | {"limit": 1}), ("search/counts", asked)):
        answer = await client.post(f"/tickets/{path}", json=body)
        assert answer.status_code == 200 and answer.json()["search"]["ignored_words"] == ["the"]


async def _refusals(w: Wired, client: httpx.AsyncClient) -> None:
    one = f"/tickets/{w.ticket}"
    for method, path, body in (
        ("GET", "/tickets/999999/version", None),
        ("GET", "/changes?limit=101", None),
        ("GET", f"{one}?limit=0", None),
        ("POST", f"{one}/notes", {"body": "x"}),
        ("POST", f"{one}/replies", {}),
        ("POST", "/tickets/search", {"text": "the"}),
        ("POST", "/tickets/search/counts", {"limit": 5}),
    ):
        answer = await client.request(method, path, json=body)
        assert 400 <= answer.status_code < 500 and answer.json()["ok"] is False


@pytest.mark.parametrize("version", VERSIONS)
def test_every_exchange_fits_the_documents(version: str) -> None:
    checked = Checked()
    w = wire(
        version=version,
        transport=checked.client,
        replies=True,
        apply_fields=ALL_FIELDS,
        bridge_fields=ALL_FIELDS,
        attachment_downloads_enabled=True,
    )

    async def run() -> None:
        await _everything(w)
        await _finding(checked.client(w.emulator, "reading"))
        await _refusals(w, checked.client(w.emulator, "reading"))
        with pytest.raises(AdapterError):
            await w.adapter.add_internal_note(w.ticket, "old", "saf-check-0009", "v1-" + "0" * 32)

    asyncio.run(run())
    assert checked.problems == []
    paths = {f"{m.upper()} {p}" for p, item in SPECS[0]["paths"].items() for m in item}
    assert {name for name, _ in checked.seen} >= paths - {
        "GET /tickets/{id}/entries",
        "GET /knowledge",
    }


def test_test_endpoints_fit_the_documents() -> None:
    checked, emulator = Checked(), BridgeEmulator()
    seed = seed_ticket("one", entries=[*_entries()]).model_dump(mode="json", exclude_none=True)
    body = {"run_id": RUN, "tickets": [seed], "knowledge": [], "templates": []}

    async def run() -> None:
        async with checked.client(emulator, "test") as http:
            assert (await http.get("/__test__/health")).status_code == 200
            made = (await http.post("/__test__/seed", json=body)).json()["objects"]
            ticket = next(o["id"] for o in made if o["type"] == "ticket")
            message = {"run_id": RUN, "from": f"customer-a@{RUN}.example.test", "text": "Hello"}
            path = f"/__test__/tickets/{ticket}"
            entry = (await http.post(f"{path}/customer-message", json=message)).json()["entry_id"]
            action = {"run_id": RUN, "action": "close", "staff_id": 5}
            assert (await http.post(f"{path}/staff-action", json=action)).status_code == 200
            assert (await http.get(f"/__test__/entries/{entry}/stored")).json()["value"] == "Hello"
            assert (await http.get(f"/__test__/runs/{RUN}")).status_code == 200
            assert (await http.delete(f"/__test__/runs/{RUN}")).json()["left"] == []
            assert emulator.desk.store.all("ticket") == emulator.desk.store.all("entry") == []

    asyncio.run(run())
    assert checked.problems == []


def _entries() -> list[dict[str, Any]]:
    moment = "2026-12-23T09:00:00Z"
    return [{"kind": "client", "body": "Hi", "created_at": moment, "files": [file()]}]


def test_keys_of_the_emulator_are_the_keys_of_the_contract() -> None:
    w = wire(replies=True)
    values = {"id": w.ticket}
    kinds = {"readingKey": "reading", "actionKey": "action"}

    async def refused(key: str, method: str, path: str) -> bool:
        async with w.emulator.http(key) as http:
            answer = await http.request(method, path, json={} if method == "POST" else None)
        return answer.status_code == 403 and answer.json()["error_code"] == "KEY_NOT_ALLOWED"

    for pattern, item in SPECS[0]["paths"].items():
        for method, operation in item.items():
            allowed = {kinds[k] for option in operation["security"] for k in option}
            for key in ("reading", "action"):
                path = pattern.format(**values)
                got = asyncio.run(refused(key, method.upper(), path))
                assert got == (key not in allowed), f"{key} {method} {pattern}"


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ('Cannot <connect> & "go"', 'Cannot  & "go"'),
        ("a &lt; b < c", "a < b < c"),
        ("before <never closed", "before"),
        ("Grüße \U0001f600 end", "Grüße  end"),
    ],
)
def test_subject_as_osticket_keeps_it(typed: str, kept: str) -> None:
    """Seen on a real 1.18.5, except the tag that is never closed, which PHP documents."""
    assert texts.subject(typed, "1.18.5") == kept


def test_degree_sign_in_a_subject_depends_on_the_version() -> None:
    assert [texts.subject("20\u00b0", v) for v in ("1.18.5", "1.18.1")] == ["20", "20\u00b0"]
