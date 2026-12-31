"""Customer replies (core ADR-013; contract, section 7). Off by default.

A reply is prepared in a process that has only the reading key: it gets the conversation, but no
address. The approver's process has the action key: it shows recipient and sender and sends once.
Both get the same ``context_token``. It covers the addresses and the subject, so a change of one
of them between approval and sending is refused by the bridge under its ticket lock.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import Any

from saf_adapter_sdk import (
    CapabilityNotSupportedError,
    ReplyContext,
    ReplyDisplay,
    ReplyLookup,
    ReplyNotPossibleError,
    ReplyRef,
    ReplyRequest,
    StaleContextError,
    StillAllowed,
    ValidationAdapterError,
    WriteTimeoutUnknownOutcome,
    unstorable_in,
)

from . import mapper, wire
from .bridge import Bridge, is_id, ticket_path
from .changes import expired, utc_seconds
from .client import before_the_write
from .config import CustomerReplySettings, OsTicketSettings

MAX_OWN_NOTES = 1000
READ_ATTEMPTS = 3


@dataclass(frozen=True)
class Conversation:
    """The whole ticket: the core's checks must not miss a part of it."""

    detail: wire.TicketDetail
    entries: list[wire.Entry]


ReadConversation = Callable[[str], Awaitable[Conversation]]


class CustomerReplies:
    def __init__(
        self,
        bridge: Bridge,
        settings: CustomerReplySettings | None,
        read: ReadConversation,
        connector: OsTicketSettings,
    ) -> None:
        self._bridge = bridge
        self._settings = settings
        self._read = read
        self._scopes = connector.department_scopes
        self._labels = connector.customer_fields

    async def enabled(self) -> bool:
        if self._settings is None:
            return False
        remote = (await self._bridge.health()).capabilities
        return remote.customer_replies and remote.hold_field

    async def _require(self) -> CustomerReplySettings:
        if self._settings is None or not await self.enabled():
            raise CapabilityNotSupportedError("customer replies are switched off")
        return self._settings

    # ------------------------------------------------------------------ context
    async def context(self, ticket_id: str, own_notes: Collection[str]) -> ReplyContext:
        settings = await self._require()
        path = ticket_path(ticket_id)
        ids = _note_ids(own_notes)
        client, shows_addresses = await self._bridge.for_replies()
        version = ""
        for _ in range(READ_ATTEMPTS):
            answer = await client.ask(
                f"{path}/reply-context", wire.ReplyContextAnswer, {"own_notes": ids}
            )
            talk = await self._read(ticket_id)
            version = answer.version_token
            if talk.detail.ticket.version_token == version:
                return self._context(answer, talk, settings, shows_addresses)
        raise StaleContextError(version, "changes while it is read")

    def _context(
        self,
        answer: wire.ReplyContextAnswer,
        talk: Conversation,
        settings: CustomerReplySettings,
        shows_addresses: bool,
    ) -> ReplyContext:
        ticket = talk.detail.ticket
        recipient = str(answer.recipient_id)
        test = answer.test_mode and recipient in settings.test_recipients
        basis = "emulator" if self._bridge.connection().emulator else "osticket_test_mode"
        return ReplyContext(
            ticket_id=str(answer.ticket_id),
            thread_ref=str(answer.thread_id),
            channel=answer.channel,
            recipient_ref=recipient,
            version_token=answer.version_token,
            context_token=answer.context_token,
            after_message_ref=str(answer.after_entry_id),
            is_test_target=test,
            test_target_basis=f"test_system:{basis}" if test else None,
            connection=self._bridge.connection(),
            requester_ref=str(talk.detail.customer.user_id),
            display=self._display(answer.display, shows_addresses),
            acl_scope=mapper.acl_scope(ticket.department_id, self._scopes),
            is_legal_or_billing_hold=answer.is_on_hold,
            subject=ticket.subject,
            number=ticket.number,
            entries=[mapper.entry(e) for e in mapper.timeline(talk.entries)],
            customer_fields=[
                (label, ticket.custom_fields[name])
                for name, label in mapper.customer_labels(ticket, self._labels).items()
            ],
        )

    def _display(self, raw: wire.Display, shows_addresses: bool) -> ReplyDisplay:
        """An approver must see where the reply goes; without that nothing can be approved."""
        system = self._bridge.address
        if not shows_addresses:
            return ReplyDisplay(system=system)
        if not raw.recipient.strip():
            raise ReplyNotPossibleError("recipient_invalid")
        if not raw.sender.strip():
            raise ReplyNotPossibleError("no_sender_address")
        return ReplyDisplay(
            recipient=raw.recipient, sender=raw.sender, subject=raw.subject, system=system
        )

    # ------------------------------------------------------------------ sending
    async def send(
        self, request: ReplyRequest, still_allowed: StillAllowed | None = None
    ) -> ReplyRef:
        """One POST. The bridge does the steps of the interface under its ticket lock: look for
        the reply, compare version, conversation and addresses, check the time, send once."""
        with before_the_write():
            settings = await self._require()
            path = ticket_path(request.ticket_id)
            await self._check_text(request.text)
            client = await self._bridge.action()
            test_only = self._test_only(request)
            if test_only:
                await self._check_test_target(request.recipient_ref, settings)
        body = _reply_body(request, test_only)

        def before() -> None:  # directly before the post; the bridge checks the time too
            if expired(request.not_after):
                raise ReplyNotPossibleError("approval_expired")
            if still_allowed is not None:
                still_allowed()

        stored = await client.write(f"{path}/replies", wire.ReplyResult, body, before=before)
        if str(stored.thread_id) != request.thread_ref:
            raise WriteTimeoutUnknownOutcome(request.correlation_id, "reply in another thread")
        return _ref(stored)

    def _test_only(self, request: ReplyRequest) -> bool:
        """A real osTicket gets replies to test recipients only, whatever the core's settings say
        (core ADR-013). Read from the connection in use, not from a setting."""
        return request.test_only or not self._bridge.connection().emulator

    async def _check_test_target(self, recipient: str, settings: CustomerReplySettings) -> None:
        health = await self._bridge.health()
        if not (health.test_mode and recipient in settings.test_recipients):
            raise ReplyNotPossibleError("not_a_test_target")

    async def _check_text(self, text: str) -> None:
        """A customer's text is never changed on its way: refused instead."""
        control = any(unicodedata.category(c) == "Cc" and c not in "\n\t" for c in text)
        replaced = wire.TEMPLATE_VARIABLE.search(text) is not None
        lost = unstorable_in(text, await self._bridge.unstorable())
        if any((control, replaced, lost)):
            raise ReplyNotPossibleError("text_not_storable")

    async def find(self, lookup: ReplyLookup) -> ReplyRef | None:
        await self._require()
        path = ticket_path(lookup.ticket_id)
        client = await self._bridge.action()
        body = {
            "thread_id": _number(lookup.thread_ref),
            "after_entry_id": _number(lookup.after_message_ref),
            "match_hash": lookup.match_hash,
        }
        found = (await client.ask(f"{path}/replies/lookup", wire.ReplyLookupResult, body)).reply
        return None if found is None else _ref(found)


def _number(value: str) -> int:
    if not is_id(value):
        raise ValidationAdapterError("not a reference of this helpdesk")
    return int(value)


def _note_ids(notes: Collection[str]) -> list[int]:
    return sorted({int(n) for n in notes if is_id(n)})[-MAX_OWN_NOTES:]


def _reply_body(request: ReplyRequest, test_only: bool) -> dict[str, Any]:
    return {
        "text": request.text,
        "recipient_id": _number(request.recipient_ref),
        "thread_id": _number(request.thread_ref),
        "after_entry_id": _number(request.after_message_ref),
        "expected_version": request.expected_version,
        "expected_context": request.expected_context,
        "own_notes": _note_ids(request.own_notes),
        "not_after": utc_seconds(request.not_after),
        "test_only": test_only,
        "correlation_id": request.correlation_id,
    }


def _ref(raw: wire.StoredReply) -> ReplyRef:
    return ReplyRef(
        message_ref=str(raw.entry_id),
        thread_ref=str(raw.thread_id),
        created_at=raw.created_at,
        delivery=raw.delivery,
        already_existed=raw.already_existed,
        crossed=raw.crossed,
        text_changed=raw.text_changed,
    )


__all__ = ["Conversation", "CustomerReplies"]
