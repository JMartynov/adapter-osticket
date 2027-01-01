"""The endpoints that only read (contract, section 6)."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterable
from typing import NamedTuple

import httpx

from . import requests, text
from .model import BOT_STAFF_ID, now, stamp
from .state import BOT, Answer, BridgeState, Call, Refused
from .store import Row

EVENT_TYPES = {
    "closed": "status_change",
    "reopened": "status_change",
    "assigned": "assignment_change",
    "released": "assignment_change",
    "transferred": "department_transfer",
}
_LANGUAGE = {"language": "en_US"}
#: Fields of a ticket that the bridge returns as they are stored.
_TICKET_FIELDS = (
    "number",
    "subject",
    "status_id",
    "priority_id",
    "department_id",
    "topic_id",
    "sla_id",
    "due_at",
    "is_overdue",
    "staff_id",
    "team_id",
    "source",
    "created_at",
    "changed_at",
)


class Sweep(NamedTuple):
    """Tickets changed after number ``start`` up to ``end``, by ascending id."""

    start: int
    end: int | None
    after_id: int
    not_before: str

    @classmethod
    def of(cls, cursor: str) -> Sweep:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        if not isinstance(value, list) or len(value) != 4:
            raise ValueError("cursor")
        return cls(*value)

    def cursor(self) -> str:
        return base64.urlsafe_b64encode(json.dumps(self).encode()).decode()

    def has(self, ticket: Row) -> bool:
        in_sweep: bool = self.start < ticket["change"] <= (self.end or 0)
        new: bool = ticket["id"] > self.after_id and ticket["changed_at"] >= self.not_before
        return in_sweep and new

    def after(self, ticket_id: int) -> Sweep:
        return self._replace(after_id=ticket_id)

    def next(self) -> Sweep:
        return Sweep(max((self.end or 0) - 1, 0), None, 0, "")


#: The stands have this field, and their setting ``custom_fields`` does not name it.
UNREADABLE_FIELD = "internal_remark"
#: Fault -> the contract of an older plugin.
OLDER = {"contract_1_0": "1.0", "contract_1_2": "1.2"}
#: The kinds osTicket sees in the headers of a mail.
MAIL_KINDS = ("auto_reply", "bulk", "bounce", "other")


class Reading(BridgeState):
    def _health(self, call: Call) -> Answer:
        call.query()
        version = self.desk.version
        old = version in ("1.18.1", "1.16.6")
        old_plugin = "contract_1_0" in self.faults
        ranges = [[f"U+{a:04X}", f"U+{b:04X}"] for a, b in text.unstorable(version)]
        warnings = ["osticket_version_outdated"] if old else []
        warnings += [] if text.has_composer(version) else ["intl_missing"]
        return 200, {
            "ok": True,
            "contract": next((OLDER[f] for f in self.faults if f in OLDER), "1.3"),
            "bridge_version": "0.0.0-emulator",
            "osticket_version": version,
            "php_version": "8.4.0",
            "server_time": stamp(now()),
            "installation_id": self.desk.keyed("installation", "")[:16],
            "test_mode": self.test_mode,
            "key": call.key,
            "bot_staff_id": BOT_STAFF_ID,
            "capabilities": {
                "notes": True,
                "customer_replies": self.customer_replies,
                "apply_fields": list(self.apply_fields),
                "hold_field": self.hold_field,
                "ticket_number_lookup": True,
                "history": True,
                "attachments": True,
                "max_attachment_bytes": self.max_attachment_bytes,
                "unstorable_characters": ranges,
                **({} if old_plugin else {"ticket_search": True}),
            },
            "articles": self._article_count(),
            "warnings": warnings,
        }

    def _article_count(self) -> dict[str, int]:
        found = [article["visibility"] for article in self.desk.store.all("faq")]
        return {kind: found.count(kind) for kind in ("public", "internal")}

    def _changes(self, call: Call) -> Answer:
        """One sweep: its end is fixed at the start, tickets by ascending id. The next sweep
        overlaps the last one, so a ticket can come twice, as with the bridge."""
        query = call.query("cursor", "since", "limit")
        sweep, limit = self._sweep(query), query.limit()
        found = [t for t in self.desk.visible_tickets() if sweep.has(t)]
        page, more = found[:limit], len(found) > limit
        following = sweep.after(page[-1]["id"]) if more else sweep.next()
        items = [
            {
                "ticket_id": t["id"],
                "changed_at": t["changed_at"],
                "version_token": self.desk.version_token(t),
            }
            for t in page
        ]
        return 200, {
            "ok": True,
            "items": items,
            "next_cursor": following.cursor(),
            "has_more": more,
        }

    def _sweep(self, query: requests.Query) -> Sweep:
        cursor, since = query.text("cursor"), query.time("since")
        if cursor is not None and since is not None:
            raise ValueError("cursor and since")
        newest = self.desk.setup["changes"]
        if cursor is None:
            return Sweep(0, newest, 0, stamp(since) if since is not None else "")
        sweep = Sweep.of(cursor)
        # A new sweep begins with this request.
        return sweep if sweep.end is not None else sweep._replace(end=newest)

    def _by_number(self, call: Call) -> Answer:
        number = call.query("number").text("number")
        if number is None or not 1 <= len(number) <= 20:
            raise ValueError("number")
        found = [t for t in self.desk.visible_tickets() if t["number"] == number]
        return 200, {
            "ok": True,
            "items": [{"ticket_id": t["id"], "number": t["number"]} for t in found],
        }

    def _file(self, number: int) -> Row:
        row = self.desk.store.rows["attachment"][number]
        size = len(base64.b64decode(row["content_base64"]))
        return {
            "attachment_id": number,
            "filename": row["filename"],
            "mime": row["mime"],
            "size_bytes": size,
        }

    def _entry(self, row: Row) -> Row:
        body = self.desk.plain(row)
        return {
            "entry_id": row["id"],
            "kind": row["kind"],
            "channel": row["channel"],
            "author": {"type": row["author"][0], "id": row["author"][1]},
            "body": body[: text.MAX_ANSWER_CHARS],
            "body_truncated": len(body) > text.MAX_ANSWER_CHARS,
            "created_at": row["created_at"],
            "edited_at": row["edited_at"],
            "is_bot": row["author"] == list(BOT),
            "correlation_id": self.desk.mark(row),
            "is_auto_reply": row["auto_kind"] in MAIL_KINDS,
            **({} if "contract_1_0" in self.faults else {"auto_kind": row["auto_kind"]}),
            "origin_ticket_id": row["origin_ticket_id"],
            "attachments": [self._file(f) for f in row["files"]],
        }

    def _ticket(self, call: Call) -> Answer:
        limit = call.query("limit").limit()
        ticket = self._find(call.ids[0])
        entries = self.desk.entries(ticket)
        user = self.desk.store.rows["user"][ticket["user_id"]]
        seen = {t["id"] for t in self.desk.visible_tickets()}
        related = [dict(r) for r in ticket["related"] if r["ticket_id"] in seen]
        if "many_related" in self.faults:  # more than the contract allows
            related += [{"ticket_id": 10_000 + n, "relation": "linked"} for n in range(150)]
        body = {
            **{name: ticket[name] for name in _TICKET_FIELDS},
            **self._custom_fields(ticket),
            **self._mark("subject", text.is_column_full(ticket["subject"])),
            "ticket_id": ticket["id"],
            "state": self.desk.state(ticket),
            "is_answered": bool(entries) and entries[-1]["kind"] == "staff",
            "is_on_hold": ticket["on_hold"] if self.hold_field else None,
            "locked_by_other_staff": ticket["locked_by"] is not None,
            "collaborator_count": len(ticket["collaborators"]),
            "version_token": self.desk.version_token(ticket),
            "related": related,
            "related_omitted": 0,
            "form_attachments": [
                {**self._file(f["attachment_id"]), "field": f["field"]}
                for f in ticket["form_files"]
            ],
        }
        return 200, {
            "ok": True,
            "ticket": body,
            "customer": {
                "user_id": user["id"],
                "organization_id": user["organization_id"],
                "is_vip": user["is_vip"],
                "facts": {},
                **self._mark("facts", []),
            },
            "entries": [self._entry(e) for e in entries[-limit:]],
            "older_entries_omitted": max(len(entries) - limit, 0),
        }

    def _custom_fields(self, ticket: Row) -> Row:
        """As on a stand, the bridge's settings name the readable fields; the others are counted."""
        given: dict[str, str] = ticket["custom_fields"]
        sent = {n: v for n, v in given.items() if n != UNREADABLE_FIELD}
        omitted = bool(given.get(UNREADABLE_FIELD)) + (ticket["on_hold"] and not self.hold_field)
        count = {} if "contract_1_0" in self.faults else {"fields_omitted": omitted}
        cut = [name for name, value in sent.items() if text.is_column_full(value)]
        return {"custom_fields": sent, **count, **self._mark("custom_fields", cut)}

    def _entries(self, call: Call) -> Answer:
        query = call.query("before", "limit")
        before, limit = query.number("before"), query.limit()
        ticket = self._find(call.ids[0])
        older = [e for e in self.desk.entries(ticket) if before is None or e["id"] < before]
        return 200, {
            "ok": True,
            "ticket_id": ticket["id"],
            "version_token": self.desk.version_token(ticket),
            "entries": [self._entry(e) for e in older[-limit:]],
            "has_more": len(older) > limit,
        }

    def _version(self, call: Call) -> Answer:
        call.query()
        ticket = self._find(call.ids[0])
        if self._fault("occ_version_bump", ticket["id"]):
            self._somebody_writes(ticket)
        return 200, {
            "ok": True,
            "ticket_id": ticket["id"],
            "version_token": self.desk.version_token(ticket),
            "changed_at": ticket["changed_at"],
        }

    def _events(self, call: Call) -> Answer:
        query = call.query("after", "since", "limit")
        after, limit = query.number("after") or 0, query.limit()
        not_before = _from(query)
        ticket = self._find(call.ids[0])
        found = [
            e
            for e in self.desk.events(ticket)
            if e["id"] > after and e["occurred_at"] >= not_before
        ]
        items = [
            {
                "event_id": e["id"],
                "type": _event_type(e),
                "name": e["name"],
                "field": e["field"],
                "old_value": e["old_value"],
                "new_value": e["new_value"],
                "actor": {"type": e["author"][0], "id": e["author"][1]},
                "is_bot": e["author"] == list(BOT),
                "occurred_at": e["occurred_at"],
            }
            for e in found[:limit]
        ]
        return 200, {
            "ok": True,
            "ticket_id": ticket["id"],
            "events": items,
            "has_more": len(found) > limit,
        }

    def _marks(self, call: Call) -> Answer:
        wanted = call.query("correlation_id").text("correlation_id")
        if wanted is not None and not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", wanted):
            raise ValueError("correlation_id")
        ticket = self._find(call.ids[0])
        notes = [
            {"note_id": e["id"], "correlation_id": mark, "created_at": e["created_at"]}
            for e in self.desk.entries(ticket)
            if (mark := self.desk.mark(e)) is not None and wanted in (None, mark)
        ]
        return 200, {"ok": True, "ticket_id": ticket["id"], "notes": notes}

    def _history(self, call: Call) -> Answer:
        limit = call.query("limit").limit()
        ticket = self._find(call.ids[0])
        found = self._other_tickets(ticket)
        names = ("number", "subject", "status_id", "created_at", "changed_at")
        items = [
            {**_only(t, names), "ticket_id": t["id"], "state": self.desk.state(t)}
            | {"same_customer": same}
            | self._mark("subject", text.is_column_full(t["subject"]))
            for same, t in found[:limit]
        ]
        return 200, {
            "ok": True,
            "ticket_id": ticket["id"],
            "items": items,
            "has_more": len(found) > limit,
        }

    def _other_tickets(self, ticket: Row) -> list[tuple[bool, Row]]:
        """The customer's own first, then the organisation's; the newest first."""
        own = ticket["user_id"]
        company = self._organization(own)
        colleagues = company is not None
        found = []
        for other in self.desk.visible_tickets():
            same = other["user_id"] == own
            related = colleagues and self._organization(other["user_id"]) == company
            if other["id"] != ticket["id"] and any((same, related)):
                found.append((same, other))
        return sorted(found, key=lambda f: (f[0], f[1]["created_at"], f[1]["id"]), reverse=True)

    def _organization(self, user_id: int) -> int | None:
        found: int | None = self.desk.store.rows["user"][user_id]["organization_id"]
        return found

    def _attachment(self, call: Call) -> Answer:
        call.query()
        number = int(call.ids[0])
        row = self.desk.store.get("attachment", number)
        if row is None or number not in self._listed_files():
            raise Refused("NOT_FOUND")
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Disposition": "attachment",
        }
        content = base64.b64decode(row["content_base64"])
        if len(content) > self.max_attachment_bytes:
            raise Refused("PAYLOAD_TOO_LARGE")
        return httpx.Response(200, content=content, headers=headers)

    def _listed_files(self) -> set[int]:
        """Files of entries and form fields of the tickets that the bot may see."""
        found: set[int] = set()
        for ticket in self.desk.visible_tickets():
            found.update(f["attachment_id"] for f in ticket["form_files"])
            for entry in self.desk.entries(ticket):
                found.update(entry["files"])
        return found

    def _knowledge(self, call: Call) -> Answer:
        query = call.query("since", "after", "limit")
        not_before = _from(query)
        rows = [r for r in self.desk.store.all("faq") if r["updated_at"] >= not_before]
        names = ("category_id", "question", "answer", "visibility", "updated_at")
        page, more = _page(rows, query)
        items = [
            {"faq_id": r["id"], **_only(r, names), **_LANGUAGE, "topic_ids": []}
            | {"answer": text.plain(r["answer"], "html")}
            | self._mark("answer", text.is_column_full(r["answer"]))
            for r in page
        ]
        return 200, {"ok": True, "items": items, "has_more": more}

    def _templates(self, call: Call) -> Answer:
        query = call.query("after", "limit")
        names = ("title", "body", "department_id", "updated_at")
        page, more = _page(self.desk.store.all("canned"), query)
        items = [
            {"template_id": r["id"], **_only(r, names), **_LANGUAGE}
            | {"body": text.plain(r["body"], "html")}
            | self._mark("body", text.is_column_full(r["body"]))
            for r in page
        ]
        return 200, {"ok": True, "items": items, "has_more": more}

    def _directory(self, call: Call) -> Answer:
        call.query()
        return 200, {"ok": True, **self.desk.directory}


def _event_type(event: Row) -> str:
    if event["name"] == "edited" and event["field"] in ("priority", "status"):
        return f"{event['field']}_change"
    return EVENT_TYPES.get(event["name"], "other")


def _from(query: requests.Query) -> str:
    """Times are compared as texts of one format; the empty one is before all."""
    since = query.time("since")
    return "" if since is None else stamp(since)


def _page(rows: list[Row], query: requests.Query) -> tuple[list[Row], bool]:
    after, limit = query.number("after") or 0, query.limit()
    found = [r for r in rows if r["id"] > after]
    return found[:limit], len(found) > limit


def _only(row: Row, names: Iterable[str]) -> Row:
    return {name: row[name] for name in names}
