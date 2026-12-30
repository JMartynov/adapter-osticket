"""On a real osTicket: the connector as a customer would configure it, over HTTP, with the
real plugin. The emulator runs the same tests without Docker in the folder above."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import secrets
from collections.abc import Coroutine, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest
from bridge_client import Bridge, Run, ago, edit_field
from saf_adapter_sdk import (
    CapabilityNotSupportedError,
    ChangeNotPossibleError,
    FieldChange,
    MetadataChangeRequest,
    MetadataPatch,
    ReplyContext,
    ReplyNotPossibleError,
    ReplyRequest,
    StaleContextError,
    TicketQuery,
    TicketSystemAdapter,
    ValidationAdapterError,
    WriteTimeoutUnknownOutcome,
)
from saf_adapter_sdk.conformance import CHECK_IDS, ConformanceTarget, StoredNote, run_check
from saf_adapter_sdk.conformance_api13 import SearchExample
from saf_ticket_sim import cli

from saf_adapter_osticket.adapter import OsTicketAdapter, create_adapter
from saf_adapter_osticket.config import EmulatorSettings
from saf_adapter_osticket.emulator import requests
from saf_adapter_osticket.emulator.server import WRITES, BridgeEmulator
from saf_adapter_osticket.emulator.test_endpoints import TestEndpoints
from saf_adapter_osticket.mapper import INCOMPLETE, OMITTED_FIELDS

pytestmark = pytest.mark.osticket_docker
T = TypeVar("T")
LOOP = asyncio.Runner()
OWN_LINK = re.compile(r'<a href="([^"]*)">\1</a>')
FIELDS = ("status", "priority", "department", "team")
RATE = {"requests_per_window": 10_000, "window_sec": 1, "max_concurrent_requests": 3}
FILE = b"synthetic log line\n" * 4000
CORE_FIXTURES = Path(__file__).resolve().parents[4] / "support-agent-core" / "fixtures"


def go(call: Coroutine[Any, Any, T]) -> T:
    """All calls in one event loop, as in a real process: connections stay open between them."""
    return LOOP.run(call)


@pytest.fixture(autouse=True)
def keys(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Generated for this stand; the connector gets them as an engineer would give them."""
    monkeypatch.setenv("OSTICKET_READING_KEY", bridge.keys.reading)
    monkeypatch.setenv("OSTICKET_ACTION_KEY", bridge.keys.action)
    yield


def settings_of(bridge: Bridge, **more: Any) -> dict[str, Any]:
    url = f"{bridge.stand.web_url}/api/ai-bridge/v1"
    return {"mode": "live", "bridge_url": url, "rate_limit": RATE, **more}


def connect(bridge: Bridge, **more: Any) -> OsTicketAdapter:
    return create_adapter(settings_of(bridge, **more))


def everything(bridge: Bridge, *recipients: str) -> dict[str, Any]:
    """The connector's own switches; the fixture ``switched_on`` sets the bridge's."""
    return settings_of(
        bridge,
        apply_fields=FIELDS,
        customer_replies={"test_recipients": recipients},
        installation_id=bridge.get("/health").body["installation_id"],
        attachment_downloads_enabled=True,
    )


# ------------------------------------------------------------------ connection


def test_a_real_osticket_is_never_an_emulator(bridge: Bridge) -> None:
    """On 127.0.0.1 and in test mode, as every stand."""
    adapter = connect(bridge)
    health = go(adapter.bridge.health())
    assert health.test_mode and health.osticket_version == bridge.stand.version
    assert adapter.reply_connection().emulator is False


def test_capabilities_are_the_emulators(bridge: Bridge) -> None:
    emulator = create_adapter({"emulator": {"osticket_version": bridge.stand.version}})
    real, assumed = go(connect(bridge).get_capabilities()), go(emulator.get_capabilities())
    differing = {"bot_actor_ref", "rate_limit_profile", "helpdesk_plugin_version"}
    differing.add("settings_sha256")  # the connection of this test has other settings
    assert real.helpdesk_plugin_version == bridge.get("/health").body["bridge_version"]
    assert real.model_dump(exclude=differing) == assumed.model_dump(exclude=differing)


# ------------------------------------------------------------------ conformance suite


class LosesAnswers(httpx.AsyncHTTPTransport):
    """The network's part of a fault: the real bridge does its work, the answer is lost."""

    def __init__(self, fault: str) -> None:
        super().__init__()
        self.fault = fault

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.fault == "rate_limit":
            return httpx.Response(429, headers={"Retry-After": "1"}, request=request)
        if self.fault == "write_not_sent" and request.url.path.endswith(WRITES):
            self.fault = "used"
            raise httpx.ConnectError("no connection", request=request)
        answer = await super().handle_async_request(request)
        ending = {"write_timeout_after_commit": "/notes", "reply_timeout_after_commit": "/replies"}
        if request.url.path.endswith(ending.get(self.fault, "/never")):
            await answer.aread()
            await answer.aclose()
            self.fault = "used"
            raise httpx.ReadTimeout("the answer is lost", request=request)
        return answer


def factory(config: Mapping[str, Any]) -> TicketSystemAdapter:
    given = dict(config)
    fault, page = given.pop("fault", None), given.pop("changes_page", None)
    adapter = create_adapter(given)
    if page is not None:
        adapter.changes_page = page
    if fault is not None:
        _break(adapter, fault)
    return adapter


def _break(adapter: OsTicketAdapter, fault: str) -> None:
    transport = LosesAnswers(fault)
    opened = adapter.bridge._open_action

    def open_broken() -> Any:
        client = opened()
        if client is not None:
            client._http._transport = transport
        return client

    adapter.bridge.reading._http._transport = transport
    adapter.bridge._open_action = open_broken


def _case(run: Run, key: str, thread: int = 1) -> dict[str, Any]:
    entries = [
        {"kind": "client" if n % 2 == 0 else "staff", "body": f"Synthetic line {n}. " * 40}
        | {"created_at": ago(days=2, seconds=-n)}
        for n in range(thread)
    ]
    customer = {"email": run.email(), "name": "Test Customer"}
    made = {"key": key, "subject": f"Case {key}", "customer": customer, "entries": entries}
    return made | {"created_at": ago(days=2)}


@pytest.fixture(scope="module")
def large(bridge: Bridge) -> Iterator[str]:
    """One long ticket for all checks; they only read it."""
    run = Run(bridge, f"t{secrets.token_hex(5)}")
    yield str(run.seed(tickets=[_case(run, "large", 230)])["ticket:large"])
    assert bridge.test("DELETE", f"/runs/{run.id}")["left"] == []


def target(bridge: Bridge, run: Run, large: str, on: bool) -> ConformanceTarget:
    encoded = {"filename": "log.txt", "mime": "text/plain"}
    encoded["content_base64"] = base64.b64encode(FILE).decode()
    first = _case(run, "one")
    first["entries"][0]["files"] = [encoded]
    second = bridge.ids["open_department"]
    hidden = _case(run, "hidden") | {"department_id": second}
    ids = run.seed(tickets=[first, _case(run, "two"), hidden])
    one, two, other = (str(ids[f"ticket:{key}"]) for key in ("one", "two", "hidden"))
    _opened_by_a_colleague(bridge, one)
    user = str(run.detail(int(two))["customer"]["user_id"])
    config = everything(bridge, user) if on else settings_of(bridge)
    config["max_messages"] = 200  # ``large`` has 230
    config["department_scopes"] = {"1": "support", str(second): "sales"}

    async def stored_note(adapter: TicketSystemAdapter, _: str, note_id: str) -> StoredNote:
        answer = await asyncio.to_thread(bridge.test, "GET", f"/entries/{note_id}/stored")
        # ``shown_value`` is what osTicket puts into the page for staff, so it is always HTML. In
        # its box line breaks show, as in <pre>, which the check knows.
        shown = answer["shown_value"]
        box = '<div style="white-space:pre-wrap">'
        assert shown.startswith(box) and shown.endswith("</div>"), shown
        # osTicket also makes a written address clickable: a link to exactly the text it shows.
        inner = OWN_LINK.sub(r"\1", shown[len(box) : -len("</div>")])
        assert answer["shown_as"] == "html"
        return StoredNote(f"<pre>{inner}</pre>", "html")

    file_id = str(run.detail(int(one))["entries"][0]["attachments"][0]["attachment_id"])
    change = MetadataPatch(status_ref=str(_closed(bridge)), priority_ref="3")
    return ConformanceTarget(
        factory=factory,
        config=config,
        ticket_id=one,
        plugin_name="osticket",
        fault_config=lambda name: {**config, "fault": name},
        large_ticket_id=large,
        incomplete_ticket_id=large,
        reply_ticket_id=two if on else None,
        stored_note=stored_note,
        attachment=(file_id, FILE) if on else None,
        metadata_change=change if on else None,
        same_customer_ticket_id=two,
        search=SearchExample(("support",), "synthetic line", one, other),
        not_sent_config={**config, "fault": "write_not_sent"},
        changes_config={**config, "changes_page": 2},
    )


def _opened_by_a_colleague(bridge: Bridge, ticket: str) -> None:
    """osTicket then moves its own time of change, but nobody wrote anything."""
    bridge.stand.query(f"UPDATE ost_ticket SET lastupdate = NOW() WHERE ticket_id = {int(ticket)}")  # noqa: S608


def _closed(bridge: Bridge) -> int:
    statuses = bridge.get("/directory").body["statuses"]
    return int(next(s["id"] for s in statuses if s["state"] == "closed"))


@pytest.mark.parametrize("check_id", CHECK_IDS)
def test_conformance_switched_off(bridge: Bridge, run: Run, large: str, check_id: str) -> None:
    result = go(run_check(check_id, target(bridge, run, large, False)))
    assert result.status == "passed", result.detail


@pytest.mark.parametrize("check_id", CHECK_IDS)
def test_conformance_switched_on(switched_on: Bridge, run: Run, large: str, check_id: str) -> None:
    result = go(run_check(check_id, target(switched_on, run, large, True)))
    assert result.status == "passed", result.detail


@pytest.mark.parametrize(("settings", "read"), [({}, 230), ({"max_messages": 200}, 200)])
def test_a_long_ticket_is_read_up_to_the_setting(
    bridge: Bridge, large: str, settings: dict[str, int], read: int
) -> None:
    bundle = go(connect(bridge, **settings).get_ticket_bundle(large))
    whole = bundle.untrimmed
    assert whole is not None and len(whole.entries) == read
    assert whole.older_entries_omitted == 230 - read
    assert whole.is_source_incomplete == bundle.is_source_incomplete == (read < 230)
    assert len(bundle.entries) + bundle.older_entries_omitted == 230


@pytest.mark.parametrize(("length", "is_cut"), [(100_000, False), (100_001, True)])
def test_a_message_that_the_bridge_cut_is_marked(
    bridge: Bridge, run: Run, length: int, is_cut: bool
) -> None:
    ticket = run.ticket()
    run.answer(ticket, "x" * length)
    bundle = go(connect(bridge).get_ticket_bundle(str(ticket)))
    copies = [b for b in (bundle, bundle.untrimmed) if b is not None]
    assert {b.is_source_incomplete for b in copies} == {is_cut}


def test_texts_that_osticket_cut_are_marked(bridge: Bridge, run: Run) -> None:
    """osTicket's columns hold 65,535 bytes; the database drops the rest without an error."""
    long = "x" * 70_000
    text = {"key": "long", "updated_at": ago(days=3)}
    article = text | {"question": "Long?", "answer": f"<p>{long}</p>", "visibility": "public"}
    ids = run.seed(
        knowledge=[article, article | {"key": "short", "question": "Short?", "answer": "Do it."}],
        templates=[text | {"title": "Long", "body": long}],
    )
    ticket = run.ticket(subject=long, fields={"product_version": long})
    adapter = connect(bridge)
    articles = {a.id: a.body for a in go(adapter.list_knowledge())}
    assert articles[f"faq_{ids['faq:long']}"].startswith(f"{INCOMPLETE}\nxxx")
    assert articles[f"faq_{ids['faq:short']}"] == "Do it."
    templates = {t.template_id: t.body for t in go(adapter.list_templates())}
    assert templates[str(ids["canned:long"])].startswith(f"{INCOMPLETE}\nxxx")
    bundle = go(adapter.get_ticket_bundle(str(ticket)))
    assert bundle.subject.startswith(INCOMPLETE) and bundle.is_source_incomplete
    assert bundle.custom_fields["product_version"].startswith(INCOMPLETE)


@pytest.mark.parametrize(
    ("settings", "incomplete"), [({}, True), ({"omitted_fields": "hint"}, False)]
)
def test_fields_that_are_not_sent_are_counted(
    bridge: Bridge, run: Run, settings: dict[str, str], incomplete: bool
) -> None:
    ticket = run.ticket(fields={"internal_remark": "Please refund it"})
    bundle = go(connect(bridge, **settings).get_ticket_bundle(str(ticket)))
    assert bundle.custom_fields[OMITTED_FIELDS].startswith("1. ")
    assert bundle.is_source_incomplete is incomplete
    assert "refund" not in repr(bundle)


def test_a_field_edited_by_staff_makes_an_older_version_stale(bridge: Bridge, run: Run) -> None:
    """The core checks form fields when a reply is drafted, not again before it is sent. So the
    version, which an approval is bound to, must change with a field."""
    ticket = run.ticket(fields={"product_version": "2026.1"})
    adapter = connect(bridge)
    before = go(adapter.get_ticket_bundle(str(ticket)))
    assert before.custom_fields == {"product_version": "2026.1"}
    edit_field(bridge, ticket, "product_version", "I want a refund")
    after = go(adapter.get_ticket_bundle(str(ticket)))
    assert after.custom_fields == {"product_version": "I want a refund"}
    assert after.version_token != before.version_token


def test_a_short_number_is_compared_with_the_ticket_number(bridge: Bridge, run: Run) -> None:
    ticket = run.ticket()
    bridge.stand.query(f"UPDATE ost_ticket SET number = '12' WHERE ticket_id = {ticket:d}")  # noqa: S608
    adapter = connect(bridge)
    for text, expected in (("12", [str(ticket)]), ("#12", [str(ticket)]), ("98", [])):
        page = go(adapter.search_tickets(TicketQuery(acl_scopes=(), text=text)))
        assert [t.ticket_id for t in page.items] == expected
        assert page.searched_fields == ("ticket number",)
    with pytest.raises(ValidationAdapterError):
        go(adapter.search_tickets(TicketQuery(acl_scopes=(), text="to")))


# ------------------------------------------------------------------ the emulator tells the truth

TEXTS = (
    "Plain\r\nlines\n\n\n\nand an end\n",
    "Angle <host> & \"quotes\" 'single' &amp; &lt;b&gt;",
    "At 20\u00b0, \u00abquoted\u00bb \u2026 \u2013",
    "Signs \U0001f600 \u00a9 \u00ae \u2122",
    "Grüße, Привет, 你好",
    "  leading and trailing  ",
    "tab\there [ref:not-an-id] <script>alert(1)</script>",
    "https://example.test/?a=1&b=2 <mailto:a@example.test>",
)
SUBJECTS = ('Cannot <connect> & "go"', "a < b", "Grüße \U0001f600 end", "It's 20\u00b0")


def _emulated(version: str, subject: str = "S") -> tuple[OsTicketAdapter, str, BridgeEmulator]:
    emulator = BridgeEmulator(EmulatorSettings.model_validate({"osticket_version": version}))
    seed = requests.SeedTicket.model_validate(
        {
            "key": "one",
            "subject": subject,
            "customer": {"email": "customer@parity01.example.test", "name": "Test Customer"},
            "created_at": ago(days=2),
            "entries": [{"kind": "client", "body": "Text", "created_at": ago(days=2)}],
        }
    )
    number = TestEndpoints(emulator.desk).add_ticket(seed, "parity01")
    adapter = create_adapter({})
    adapter.bridge.reading._http = emulator.http()
    return adapter, str(number), emulator


@pytest.mark.parametrize("text", TEXTS)
def test_note_is_stored_as_on_the_emulator(bridge: Bridge, run: Run, text: str) -> None:
    async def written(adapter: OsTicketAdapter, ticket: str) -> tuple[bool, str]:
        done = await adapter.add_internal_note(ticket, text, "saf-parity-0001")
        return done.text_changed, (await adapter.get_ticket_bundle(ticket)).entries[-1].body

    real = go(written(connect(bridge), str(run.ticket())))
    assert real == go(written(*_emulated(bridge.stand.version)[:2]))


@pytest.mark.parametrize("subject", SUBJECTS)
def test_subject_is_stored_as_on_the_emulator(bridge: Bridge, run: Run, subject: str) -> None:
    real = go(connect(bridge).get_ticket_bundle(str(run.ticket(subject=subject)))).subject
    adapter, number, _ = _emulated(bridge.stand.version, subject)
    assert real == go(adapter.get_ticket_bundle(number)).subject


def test_status_events_are_the_emulators(bridge: Bridge, run: Run) -> None:
    """What osTicket leaves out stays unknown: the old status, and the new one of "reopened"."""

    async def events(adapter: OsTicketAdapter, ticket: str) -> list[tuple[Any, ...]]:
        found = await adapter.list_audit_events(ticket)
        kept = [e for e in found if e.event_type == "status_change"]
        return [(e.field, e.old_value, e.new_value, e.is_agent_action) for e in kept]

    ticket = run.ticket()
    adapter, number, emulator = _emulated(bridge.stand.version)
    for action in ("close", "reopen"):
        run.act(ticket, action)
        body = {"run_id": "parity01", "action": action, "staff_id": 5}
        path = f"/__test__/tickets/{number}/staff-action"
        assert go(emulator.http("test").post(path, json=body)).status_code < 300
    real = go(events(connect(bridge), str(ticket)))
    assert real == go(events(adapter, number))
    assert [new for _, _, new, _ in real] == ["3", None]


# ------------------------------------------------------------------ field changes


def change(bridge: Bridge, ticket: int, *changes: FieldChange) -> MetadataChangeRequest:
    return MetadataChangeRequest(
        ticket_id=str(ticket),
        changes=changes,
        expected_version=bridge.get(f"/tickets/{ticket}/version").body["version_token"],
        correlation_id=f"saf-{secrets.token_hex(6)}",
        not_after=datetime.now(UTC) + timedelta(minutes=5),
    )


def facts(run: Run, ticket: int) -> tuple[Any, ...]:
    found = run.detail(ticket)["ticket"]
    return tuple(found[n] for n in ("status_id", "priority_id", "department_id", "version_token"))


def test_field_changes_are_off_after_installation(bridge: Bridge, run: Run) -> None:
    ticket = run.ticket()
    before = facts(run, ticket)
    adapter = create_adapter(everything(bridge))
    closing = FieldChange(field="status_ref", old_value="1", new_value=str(_closed(bridge)))
    assert go(adapter.get_capabilities()).metadata_apply_fields == frozenset()
    with pytest.raises(CapabilityNotSupportedError):
        go(adapter.apply_metadata_change(change(bridge, ticket, closing)))
    assert facts(run, ticket) == before


def test_change_with_one_impossible_field_changes_nothing(switched_on: Bridge, run: Run) -> None:
    ticket = run.ticket()
    before = facts(run, ticket)
    adapter = create_adapter(everything(switched_on))
    priority = FieldChange(
        field="priority_ref", old_value=str(before[1]), new_value="1" if before[1] != 1 else "3"
    )
    nowhere = FieldChange(field="group_ref", old_value=str(before[2]), new_value="999999")
    with pytest.raises(ChangeNotPossibleError, match="target_not_available"):
        go(adapter.apply_metadata_change(change(switched_on, ticket, priority, nowhere)))
    assert facts(run, ticket) == before
    go(adapter.apply_metadata_change(change(switched_on, ticket, priority)))
    assert str(facts(run, ticket)[1]) == priority.new_value


def test_a_person_is_not_offered(switched_on: Bridge, run: Run) -> None:
    caps = go(create_adapter(everything(switched_on)).get_capabilities())
    assert caps.metadata_apply_fields == {
        "status_ref",
        "priority_ref",
        "group_ref",
        "assigned_team_ref",
    }


# ------------------------------------------------------------------ customer replies


def reply_to(context: ReplyContext, text: str, **more: Any) -> ReplyRequest:
    return ReplyRequest.model_validate(
        {
            "ticket_id": context.ticket_id,
            "thread_ref": context.thread_ref,
            "recipient_ref": context.recipient_ref,
            "text": text,
            "after_message_ref": context.after_message_ref,
            "expected_version": context.version_token,
            "expected_context": context.context_token,
            "correlation_id": f"saf-{secrets.token_hex(6)}",
            "not_after": datetime.now(UTC) + timedelta(minutes=5),
            "test_only": True,
            **more,
        }
    )


@pytest.fixture
def replying(
    switched_on: Bridge, run: Run, monkeypatch: pytest.MonkeyPatch
) -> tuple[OsTicketAdapter, OsTicketAdapter, str]:
    """The process that prepares, without the action key, and the one that approves."""
    ticket = run.ticket()
    config = everything(switched_on, str(run.detail(ticket)["customer"]["user_id"]))
    preparing, approving = create_adapter(config), create_adapter(config)
    go(approving.bridge.action())
    monkeypatch.delenv("OSTICKET_ACTION_KEY")
    return preparing, approving, str(ticket)


def test_reply_goes_out_once(
    bridge: Bridge, run: Run, replying: tuple[OsTicketAdapter, OsTicketAdapter, str]
) -> None:
    preparing, approving, ticket = replying
    text = "Hello,\nplease try <again> & tell us."
    before = len(bridge.mails(run.email()))
    prepared, approved = (
        go(preparing.get_reply_context(ticket)),
        go(approving.get_reply_context(ticket)),
    )
    assert prepared.display.recipient == "" and run.email() in approved.display.recipient
    assert prepared.context_token == approved.context_token
    assert prepared.subject == approved.subject == "Cannot connect"
    assert run.email() not in prepared.model_dump_json()
    assert prepared.is_test_target and prepared.connection is not None
    assert prepared.connection.emulator is False
    wanted = reply_to(prepared, text)
    first, again = (
        go(approving.send_customer_reply(wanted)),
        go(approving.send_customer_reply(wanted)),
    )
    assert (first.already_existed, again.already_existed) == (False, True)
    assert first.message_ref == again.message_ref
    assert go(approving.find_customer_reply(wanted.lookup())) is not None
    mails = bridge.mails(run.email())
    assert len(mails) == before + 1
    assert text.splitlines()[1] in bridge.mail_text(mails[0]["ID"])


def test_an_unlisted_recipient_gets_nothing_whatever_the_core_asks(
    switched_on: Bridge, run: Run
) -> None:
    ticket = run.ticket()
    customer = int(run.detail(ticket)["customer"]["user_id"])
    adapter = create_adapter(everything(switched_on, str(customer + 1)))
    context = go(adapter.get_reply_context(str(ticket)))
    assert not context.is_test_target
    before = (switched_on.mail_count(), run.detail(ticket)["entries"])
    with pytest.raises(ReplyNotPossibleError, match="not_a_test_target"):
        go(adapter.send_customer_reply(reply_to(context, "Hello", test_only=False)))
    assert (switched_on.mail_count(), run.detail(ticket)["entries"]) == before


def test_a_new_message_after_the_approval_stops_the_reply(
    bridge: Bridge, run: Run, replying: tuple[OsTicketAdapter, OsTicketAdapter, str]
) -> None:
    preparing, approving, ticket = replying
    wanted = reply_to(go(preparing.get_reply_context(ticket)), "Please try again.")
    run.answer(int(ticket), "It is solved, thank you.")
    before = bridge.mail_count()
    with pytest.raises(StaleContextError):
        go(approving.send_customer_reply(wanted))
    assert bridge.mail_count() == before


def test_a_customer_who_is_not_listed_gets_no_test_reply(switched_on: Bridge, run: Run) -> None:
    ticket = str(run.ticket())
    adapter = create_adapter(everything(switched_on, "999999"))
    context = go(adapter.get_reply_context(ticket))
    assert not context.is_test_target
    with pytest.raises(ReplyNotPossibleError, match="not_a_test_target"):
        go(adapter.send_customer_reply(reply_to(context, "Hello")))


def test_text_that_osticket_would_change_is_not_sent(
    bridge: Bridge, replying: tuple[OsTicketAdapter, OsTicketAdapter, str]
) -> None:
    preparing, approving, ticket = replying
    wanted = reply_to(go(preparing.get_reply_context(ticket)), "Fine \U0001f600")
    before = bridge.mail_count()
    with pytest.raises(ReplyNotPossibleError, match="text_not_storable"):
        go(approving.send_customer_reply(wanted))
    assert bridge.mail_count() == before


# ------------------------------------------------------------------ errors and logs


def test_disabled_address_is_a_certain_failure(bridge: Bridge, run: Run) -> None:
    """osTicket's own answer for an address without a plugin; the connector relies on it."""
    answer = httpx.post(f"{bridge.stand.web_url}/api/no-such-plugin/v1/tickets/1/notes", json={})
    assert (answer.status_code, answer.text.strip()) == (400, "URL not supported")


def test_lost_answer_to_a_note_is_found(bridge: Bridge, run: Run) -> None:
    ticket = str(run.ticket())
    adapter = factory(settings_of(bridge) | {"fault": "write_timeout_after_commit"})
    with pytest.raises(WriteTimeoutUnknownOutcome):
        go(adapter.add_internal_note(ticket, "Text", "saf-lost-0001"))
    assert go(connect(bridge).find_note_by_correlation_id(ticket, "saf-lost-0001")) is not None


def test_note_after_a_colleague_wrote(bridge: Bridge, run: Run) -> None:
    ticket = run.ticket()
    adapter = connect(bridge)
    seen = go(adapter.get_ticket_bundle(str(ticket))).version_token
    run.act(ticket, "reply", text="I take this one.")
    with pytest.raises(StaleContextError):
        go(adapter.add_internal_note(str(ticket), "Text", "saf-race-0001", expected_version=seen))
    assert go(adapter.find_note_by_correlation_id(str(ticket), "saf-race-0001")) is None


def test_logs_hold_no_text_address_or_key(
    bridge: Bridge, run: Run, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ticket = str(run.ticket("private words"))
    caplog.clear()
    adapter = connect(bridge)
    go(adapter.get_ticket_bundle(ticket))
    go(connect(bridge).add_internal_note(ticket, "private words", "saf-logs-0001"))
    assert "/tickets/{id}" in caplog.text
    private = {"text": "private words", "address": run.email()}
    keys = {"reading key": bridge.keys.reading, "action key": bridge.keys.action}
    shown = [name for name, value in (private | keys).items() if value in caplog.text]
    assert shown == []  # names only: a failure must not print a key


# ------------------------------------------------------------------ ticket-sim


@pytest.mark.skipif(not CORE_FIXTURES.is_dir(), reason="no checkout of support-agent-core")
def test_generic_suite(
    bridge: Bridge,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OSTICKET_TEST_KEY", bridge._test_key)
    monkeypatch.setenv("SAF_TEST_MODE", "1")
    args = ["all", "--adapter", "osticket", "--backend", "live", "--allow-live-sandbox"]
    args += ["--fixtures", str(CORE_FIXTURES / "generic_suite_v1.jsonl")]
    args += ["--knowledge", str(CORE_FIXTURES / "generic_knowledge_v1.jsonl")]
    args += ["--run-id", f"live{secrets.token_hex(3)}", "--state-dir", str(tmp_path)]
    url = settings_of(bridge)["bridge_url"]
    code = cli.main([*args, "--set", f"bridge_url={url}"])
    out = json.loads(capsys.readouterr().out)
    # The race of gen_10 is a fault that only the emulator can inject; the real one is
    # test_note_after_a_colleague_wrote. The same goes for the lost answer of gen_09, see
    # test_lost_answer_to_a_note_is_found.
    assert (code, out["verify"]["failed"]) == (1, {"gen_10_occ_race:stale_context": "SUCCEEDED"})
    assert set(out["run"].values()) == {"SUCCEEDED"} and len(out["run"]) == 10
    assert not out["cleanup"]["warnings"]
