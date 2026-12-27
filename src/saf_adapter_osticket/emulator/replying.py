"""Customer replies (contract, section 7). Nothing is really sent: see ``HelpDesk.sent``."""

from __future__ import annotations

import httpx
from saf_adapter_sdk import reply_match_hash

from ..wire import TEMPLATE_VARIABLE
from . import requests, text
from .model import Role, now
from .state import BOT, Answer, BridgeState, Call, Refused
from .store import Row


class Replies(BridgeState):
    def _replies_on(self) -> None:
        if not (self.customer_replies and self.hold_field):
            raise Refused("FEATURE_DISABLED")

    def _reply_refusal(self, ticket: Row) -> str | None:
        state = self.desk.state(ticket)
        user = self.desk.store.rows["user"][ticket["user_id"]]
        client = [e for e in self.desk.entries(ticket) if e["kind"] == "client"]
        checks = {
            "ticket_merged": ticket["merged_into"] is not None,
            "ticket_archived": state == "archived",
            "ticket_closed": state == "closed",
            "locked": ticket["locked_by"] is not None,
            "additional_recipients": bool(ticket["collaborators"]),
            "recipient_blocked": bool(user.get("blocked")),
            "recipient_invalid": "@" not in user["email"],
            "no_customer_message": not client,
            "no_sender_address": not self.desk.setup.get("sender", "x"),
        }
        return next((reason for reason, holds in checks.items() if holds), None)

    def _reply_context(self, call: Call) -> Answer:
        self._replies_on()
        ticket = self._find(call.ids[0])
        asked: requests.ReplyContext = call.body(requests.ReplyContext)
        reason = self._reply_refusal(ticket)
        if reason is not None:
            raise Refused("REPLY_NOT_POSSIBLE", reason)
        shown = self.desk.addresses(ticket)
        return 200, {
            "ok": True,
            "ticket_id": ticket["id"],
            "thread_id": ticket["id"],
            "channel": "email",
            "recipient_id": ticket["user_id"],
            "version_token": self.desk.version_token(ticket),
            "context_token": self.desk.context_token(ticket, asked.own_notes),
            "after_entry_id": self.desk.other_entries(ticket, asked.own_notes)[-1],
            "is_on_hold": ticket["on_hold"],
            "test_mode": self.test_mode,
            "display": shown if call.key == "action" else dict.fromkeys(shown, ""),
        }

    def _reply(self, call: Call) -> Answer:
        self._replies_on()
        asked: requests.Reply = call.body(requests.Reply)
        self._check_reply_text(asked.text)
        ticket = self._find(call.ids[0])
        found = self._stored_reply(ticket, asked.after_entry_id, reply_match_hash(asked.text))
        if found is not None:
            new = {"new_version": self.desk.version_token(ticket)}
            return 200, {"ok": True, **self._reply_result(ticket, found, existed=True), **new}
        if asked.test_only and not self.test_mode:
            raise Refused("FEATURE_DISABLED")
        self._check_reply(ticket, asked)
        if self._fault("busy"):
            raise Refused("BUSY")
        return self._send(call, ticket, asked)

    def _check_reply(self, ticket: Row, asked: requests.Reply) -> None:
        """In the plugin's order: a ticket that can get no reply is named before a changed one."""
        reason = self._reply_refusal(ticket)
        if reason is not None:
            raise Refused("REPLY_NOT_POSSIBLE", reason)
        if self._bound(ticket, asked.own_notes) != (
            asked.expected_version,
            asked.expected_context,
            asked.recipient_id,
            asked.thread_id,
        ):
            raise Refused("STALE_CONTEXT")
        reason = self._sending_refusal(ticket, asked)
        if reason is not None:
            raise Refused("REPLY_NOT_POSSIBLE", reason)

    def _check_reply_text(self, value: str) -> None:
        if text.has_control(value) or len(text.stored(value).encode()) > text.MAX_BYTES:
            raise ValueError("text")
        version = self.desk.version
        refused = [*text.lost(value, version), *text.not_surely_composed(value, version)]
        reasons = [f"U+{ord(c):04X}" for c in dict.fromkeys(refused)]
        reasons += ["%{"] if TEMPLATE_VARIABLE.search(value) else []
        if reasons:
            raise Refused("TEXT_NOT_STORABLE", *reasons)

    def _bound(self, ticket: Row, own_notes: list[int]) -> tuple[str, str, int, int]:
        """What an approval names: version, context, recipient and thread."""
        context = self.desk.context_token(ticket, own_notes)
        return self.desk.version_token(ticket), context, ticket["user_id"], ticket["id"]

    @staticmethod
    def _sending_refusal(ticket: Row, asked: requests.Reply) -> str | None:
        if ticket["on_hold"]:
            return "on_hold"
        return "approval_expired" if now() >= requests.time_of(asked.not_after) else None

    def _send(self, call: Call, ticket: Row, asked: requests.Reply) -> Answer:
        crossed = self._fault("reply_crosses")
        if crossed:
            self.desk.customer_message(ticket, "One more thing.", ticket["user_id"])
        value = text.stored(text.white_space(asked.text))
        entry = self.desk.add_entry(ticket, Role("staff", BOT), value, channel="other")
        address = self.desk.store.rows["user"][ticket["user_id"]]["email"]
        self.desk.sent.append((address, asked.text))
        if self._fault("reply_timeout_after_commit"):
            raise httpx.ReadTimeout("emulated: the answer is lost", request=call.request)
        result = self._reply_result(ticket, entry, existed=False) | {"crossed": crossed}
        return 201, {"ok": True, **result, "new_version": self.desk.version_token(ticket)}

    def _stored_reply(self, ticket: Row, after: int, match_hash: str) -> Row | None:
        for entry in self.desk.entries(ticket):
            own = entry["kind"] == "staff" and entry["author"] == list(BOT)
            if not own or entry["id"] <= after:
                continue
            if reply_match_hash(self.desk.plain(entry)) == match_hash:
                return entry
        return None

    @staticmethod
    def _reply_result(ticket: Row, entry: Row, *, existed: bool) -> Row:
        return {
            "entry_id": entry["id"],
            "ticket_id": ticket["id"],
            "thread_id": ticket["id"],
            "created_at": entry["created_at"],
            "delivery": "unknown",
            "already_existed": existed,
            "crossed": False,
            "text_changed": False,
        }

    def _lookup(self, call: Call) -> Answer:
        self._replies_on()
        ticket = self._find(call.ids[0])
        asked: requests.Lookup = call.body(requests.Lookup)
        found = None
        if asked.thread_id == ticket["id"]:
            found = self._stored_reply(ticket, asked.after_entry_id, asked.match_hash)
        reply = None if found is None else self._reply_result(ticket, found, existed=True)
        return 200, {"ok": True, "reply": reply}
