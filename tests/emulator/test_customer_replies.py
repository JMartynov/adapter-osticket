"""T-09: customer replies are off by default. Prepared with the reading key, approved and sent with
the action key; the token both get binds recipient, sender and subject (core ADR-013)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from emulated import VERSIONS, Wired, wire
from saf_adapter_sdk import (
    AuthError,
    CapabilityNotSupportedError,
    ReplyContext,
    ReplyNotPossibleError,
    ReplyRequest,
    StaleContextError,
    WriteTimeoutUnknownOutcome,
)

from saf_adapter_osticket.adapter import OsTicketAdapter
from saf_adapter_osticket.bridge import Bridge
from saf_adapter_osticket.client import BridgeClient
from saf_adapter_osticket.emulator.model import Role
from saf_adapter_osticket.emulator.server import BASE_URL, BridgeEmulator

TEXT = "Hello,\nplease try <again>."
CHANGED = ("At 20\u00b0", "\u00abquoted\u00bb", "ok \U0001f600", "a\x07b")
VARIABLES = ("Hi %{signature}", "Hi %%7Bsignature}")


def context(w: Wired, own: tuple[str, ...] = ()) -> ReplyContext:
    return asyncio.run(w.adapter.get_reply_context(w.ticket, own))


def preparing(w: Wired) -> Wired:
    """The process of the MCP server: the same helpdesk, only the reading key."""
    bridge = Bridge(BridgeClient(w.emulator.http()), lambda: None)
    return Wired(w.emulator, OsTicketAdapter(w.adapter.settings, bridge), w.ticket)


def request(approved: ReplyContext, text: str = TEXT, **values: Any) -> ReplyRequest:
    return ReplyRequest.model_validate(
        {
            "ticket_id": approved.ticket_id,
            "thread_ref": approved.thread_ref,
            "recipient_ref": approved.recipient_ref,
            "text": text,
            "after_message_ref": approved.after_message_ref,
            "expected_version": approved.version_token,
            "expected_context": approved.context_token,
            "correlation_id": "saf-reply-0001",
            "not_after": datetime.now(UTC) + timedelta(minutes=5),
            **values,
        }
    )


def send(w: Wired, wanted: ReplyRequest) -> Any:
    return asyncio.run(w.adapter.send_customer_reply(wanted))


# ------------------------------------------------------------------ off by default


@pytest.mark.parametrize("bridge_on", [False, True])
def test_one_switch_alone_is_not_enough(bridge_on: bool) -> None:
    w = wire(customer_replies=None if bridge_on else {})
    w.emulator.customer_replies = w.emulator.hold_field = bridge_on
    assert not asyncio.run(w.adapter.get_capabilities()).supports_customer_replies
    with pytest.raises(CapabilityNotSupportedError):
        context(w)


def test_without_a_hold_field_replies_stay_off() -> None:
    w = wire(replies=True)
    w.emulator.hold_field = False
    with pytest.raises(CapabilityNotSupportedError):
        context(w)


# ------------------------------------------------------------------ two processes


def test_preparing_sees_no_address_but_the_subject_and_the_same_token() -> None:
    w = wire(replies=True)
    prepared, approved = context(preparing(w)), context(w)
    shown = prepared.display
    assert shown.recipient == shown.sender == shown.subject == ""
    assert "@" in approved.display.recipient and "@" in approved.display.sender
    assert "@" not in prepared.model_dump_json()
    # The core's rules for stop topics read it together with the messages.
    assert prepared.subject == approved.subject == "Synthetic question first"
    # Everything the core signs and compares between the two processes.
    for name in ("thread_ref", "recipient_ref", "version_token", "context_token"):
        assert getattr(prepared, name) == getattr(approved, name)
    assert prepared.after_message_ref == approved.after_message_ref
    # The approver compares it with osTicket's pages, which do not show the id (core #117).
    assert prepared.number == approved.number == w.row["number"] != w.ticket
    assert prepared.is_test_target and approved.is_test_target


def test_preparing_process_cannot_send_or_look_up() -> None:
    w = wire(replies=True)
    weak = preparing(w)
    wanted = request(context(weak))
    with pytest.raises(AuthError):
        send(weak, wanted)
    with pytest.raises(AuthError):
        asyncio.run(weak.adapter.find_customer_reply(wanted.lookup()))
    assert w.emulator.desk.sent == []


@pytest.mark.parametrize("change", ["recipient", "name", "sender", "subject", "message"])
def test_what_the_approver_saw_is_what_is_sent(change: str) -> None:
    """A change after the approval sends nothing, also when only the address changed."""
    w = wire(replies=True)
    wanted = request(context(preparing(w)))
    desk = w.emulator.desk
    if change == "recipient":
        desk.store.rows["user"][1]["email"] = "someone-else@run00001.example.test"
    elif change == "name":
        desk.store.rows["user"][1]["name"] = "Someone Else"
    elif change == "sender":
        desk.setup["sender"] = "other@example.test"
    elif change == "subject":
        w.row["subject"] = "Another subject"
    else:
        desk.customer_message(w.row, "Solved, thank you", 1)
    with pytest.raises(StaleContextError):
        send(w, wanted)
    assert desk.sent == []


@pytest.mark.parametrize("missing", ["recipient", "sender"])
def test_an_approver_never_gets_an_empty_address(
    missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The core would show "not reported"; a person must not approve that."""
    w = wire(replies=True)
    addresses = w.emulator.desk.addresses
    monkeypatch.setattr(
        w.emulator.desk, "addresses", lambda ticket: {**addresses(ticket), missing: " "}
    )
    with pytest.raises(ReplyNotPossibleError):
        context(w)
    assert context(preparing(w)).display.recipient == ""


def test_two_keys_of_two_helpdesks_are_refused() -> None:
    w, other = wire(replies=True), wire(replies=True)
    mixed = Bridge(
        BridgeClient(w.emulator.http()), lambda: BridgeClient(other.emulator.http("action"))
    )
    w.adapter = OsTicketAdapter(w.adapter.settings, mixed)
    with pytest.raises(AuthError, match="different"):
        context(w)


# ------------------------------------------------------------------ sending


@pytest.mark.parametrize("version", VERSIONS)
def test_reply_is_sent_once_and_found(version: str) -> None:
    w = wire(replies=True, version=version)
    wanted = request(context(w))
    first, again = send(w, wanted), send(w, wanted)
    assert not first.already_existed and again.already_existed
    assert first.message_ref == again.message_ref and first.delivery == "unknown"
    assert [text for _, text in w.emulator.desk.sent] == [TEXT]
    assert context(w).entries[-1].body == TEXT


def test_lost_answer_is_looked_up() -> None:
    w = wire(["reply_timeout_after_commit"], replies=True)
    wanted = request(context(w))
    with pytest.raises(WriteTimeoutUnknownOutcome):
        send(w, wanted)
    assert asyncio.run(w.adapter.find_customer_reply(wanted.lookup())) is not None
    assert w.posts("/replies") == 1 and len(w.emulator.desk.sent) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 408, 410])
def test_a_proxy_that_answers_after_the_reply_was_sent(status: int) -> None:
    """The reply is out. A certain failure would let somebody send it a second time."""

    def transport(emulator: BridgeEmulator, key: str) -> httpx.AsyncClient:
        def handle(request: httpx.Request) -> httpx.Response:
            answer = emulator.handle(request)
            sent = request.url.path.endswith("/replies")
            return httpx.Response(status, html="<h1>Error</h1>") if sent else answer

        headers = {"X-API-Key": emulator.keys[key]}
        mock = httpx.MockTransport(handle)
        return httpx.AsyncClient(transport=mock, base_url=BASE_URL, headers=headers)

    w = wire(replies=True, transport=transport)
    wanted = request(context(w))
    with pytest.raises(WriteTimeoutUnknownOutcome):
        send(w, wanted)
    assert len(w.emulator.desk.sent) == w.posts("/replies") == 1
    assert asyncio.run(w.adapter.find_customer_reply(wanted.lookup())) is not None


def test_an_ordinary_coded_link_is_sent_and_a_note_keeps_a_variable() -> None:
    w = wire(replies=True)
    send(w, request(context(w), "See https://example.test/?q=%7Ba%7D"))
    done = asyncio.run(w.adapter.add_internal_note(w.ticket, VARIABLES[0], "saf-test-0009"))
    assert not done.text_changed


def test_message_that_crossed_is_reported() -> None:
    w = wire(["reply_crosses"], replies=True)
    assert send(w, request(context(w))).crossed


@pytest.mark.parametrize(
    "text", ["At 20\u00b0", "\u00abquoted\u00bb", "ok \U0001f600", "a\x07b", *VARIABLES]
)
def test_text_osticket_would_change_is_refused_before_a_request(text: str) -> None:
    w = wire(replies=True)
    wanted = request(context(w), text)
    with pytest.raises(ReplyNotPossibleError, match="text_not_storable"):
        send(w, wanted)
    assert w.posts("/replies") == 0


def test_after_the_approval_ended() -> None:
    w = wire(replies=True)
    late = request(context(w), not_after=datetime.now(UTC) - timedelta(seconds=1))
    with pytest.raises(ReplyNotPossibleError, match="approval_expired"):
        send(w, late)
    assert w.posts("/replies") == 0


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"status_id": 3}, "ticket_closed"),
        ({"status_id": 4}, "ticket_archived"),
        ({"merged_into": 9}, "ticket_merged"),
        ({"locked_by": 5}, "locked"),
        ({"collaborators": [9]}, "additional_recipients"),
    ],
)
def test_no_safe_place_to_send_to(change: dict[str, Any], reason: str) -> None:
    w = wire(replies=True)
    w.row.update(change)
    with pytest.raises(ReplyNotPossibleError) as caught:
        context(w)
    assert caught.value.reason == reason


def test_a_ticket_closed_after_the_approval_is_named_before_the_change() -> None:
    """The plugin's order; "changed" would send the approver back for nothing."""
    w = wire(replies=True)
    approved = request(context(w))
    w.row["status_id"] = 3
    with pytest.raises(ReplyNotPossibleError, match="ticket_closed"):
        send(w, approved)
    assert not w.emulator.desk.sent


def test_a_hold_is_reported_and_refused_when_sending() -> None:
    w = wire(replies=True)
    w.row["on_hold"] = True
    found = context(w)
    assert found.is_legal_or_billing_hold
    with pytest.raises(ReplyNotPossibleError, match="on_hold"):
        send(w, request(found))


def test_a_conversation_that_cannot_be_read_completely_is_refused() -> None:
    w = wire(replies=True)
    w.emulator.desk.add_entry(w.row, Role("client", ("user", 1)), "x" * 100_001)
    with pytest.raises(ReplyNotPossibleError, match="too_long"):
        context(w)


# ------------------------------------------------------------------ test targets


def test_only_an_allowlisted_customer_of_a_test_system_is_a_test_target() -> None:
    assert context(wire(replies=True)).is_test_target
    other = wire(replies=True, customer_replies={"test_recipients": ["99"]})
    assert not context(other).is_test_target
    with pytest.raises(ReplyNotPossibleError, match="not_a_test_target"):
        send(other, request(context(other), test_only=True))
    real = wire(replies=True, test_mode=False)
    assert not context(real).is_test_target
    with pytest.raises(ReplyNotPossibleError, match="not_a_test_target"):
        send(real, request(context(real), test_only=True))
    assert other.emulator.desk.sent == real.emulator.desk.sent == []


def _not_the_emulator(emulator: BridgeEmulator, key: str) -> httpx.AsyncClient:
    """The same helpdesk over a connection that is not proven to be the emulator."""
    headers = {"X-API-Key": emulator.keys[key]}
    return httpx.AsyncClient(
        transport=httpx.MockTransport(emulator.handle),
        base_url=BASE_URL,
        headers=headers,
    )


@pytest.mark.parametrize("closed_by", ["recipient", "system"])
def test_a_real_system_checks_the_recipient_even_if_the_core_does_not_ask(closed_by: str) -> None:
    """``test_targets_only: false`` in the core must not open replies to real customers."""
    given: dict[str, Any] = (
        {"customer_replies": {"test_recipients": ["99"]}}
        if closed_by == "recipient"
        else {"test_mode": False}
    )
    w = wire(replies=True, transport=_not_the_emulator, **given)
    assert not w.adapter.reply_connection().emulator
    with pytest.raises(ReplyNotPossibleError, match="not_a_test_target"):
        send(w, request(context(w), test_only=False))
    assert w.posts("/replies") == 0 and w.emulator.desk.sent == []


def test_a_real_system_is_told_that_only_test_recipients_are_allowed() -> None:
    bodies: list[Any] = []

    def transport(emulator: BridgeEmulator, key: str) -> httpx.AsyncClient:
        client = _not_the_emulator(emulator, key)

        async def note(sent: httpx.Request) -> None:
            if sent.url.path.endswith("/replies"):
                bodies.append(json.loads(sent.content))

        client.event_hooks = {"request": [note]}
        return client

    w = wire(replies=True, transport=transport)
    send(w, request(context(w), test_only=False))
    assert [b["test_only"] for b in bodies] == [True]
    assert len(w.emulator.desk.sent) == 1


def test_the_core_has_the_last_word_after_the_wait_for_the_limit() -> None:
    w = wire(replies=True)
    wanted, steps = request(context(w)), []
    client = asyncio.run(w.adapter.bridge.action())
    turn = client._limiter.turn

    @asynccontextmanager
    async def waited() -> AsyncGenerator[None, None]:
        async with turn():
            steps.append("waited")
            yield

    def stop() -> None:
        steps.append("asked")
        raise RuntimeError("switched off")

    client._limiter.turn = waited  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="switched off"):
        asyncio.run(w.adapter.send_customer_reply(wanted, stop))
    assert steps[-2:] == ["waited", "asked"] and w.posts("/replies") == 0
    asyncio.run(w.adapter.send_customer_reply(wanted, lambda: None))
    assert w.posts("/replies") == 1


def test_an_approval_that_ends_during_the_wait_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = wire(replies=True)
    wanted = request(context(w))
    client = asyncio.run(w.adapter.bridge.action())
    turn = client._limiter.turn

    @asynccontextmanager
    async def long_wait() -> AsyncGenerator[None, None]:
        async with turn():
            monkeypatch.setattr("saf_adapter_osticket.replies.expired", lambda _: True)
            yield

    client._limiter.turn = long_wait  # type: ignore[method-assign]
    with pytest.raises(ReplyNotPossibleError, match="approval_expired"):
        send(w, wanted)
    assert w.posts("/replies") == 0
