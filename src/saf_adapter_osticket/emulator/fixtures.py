"""Cases in the format of the core's ``generic_suite_v1.jsonl`` as seeds of the test endpoints.

The same seeds go to the emulator and to a test stand, so both hold the same tickets. What osTicket
does not know (deals, validity dates of articles) is left out, not imitated.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from saf_adapter_sdk import ValidationAdapterError

from . import requests, text
from .model import now, stamp

if TYPE_CHECKING:
    from .server import BridgeEmulator

PRIORITIES = {"LOW": "low", "MEDIUM": "normal", "HIGH": "high", "URGENT": "emergency"}
_SOURCES = {"email": "email", "web": "web", "phone": "phone", "api": "api"}
_EVENTS = {
    "assignment_change": "assigned",
    "group_transfer": "transferred",
    "escalated": "transferred",
    "priority_change": "edited",
}
_HTML = re.compile(r"\s*<[a-zA-Z][^>]*>")
_SLUG = re.compile(r"[^a-z0-9]+")
PRELOAD_RUN = "preload0"


def bridge_run_id(run_id: str) -> str:
    """The contract allows 8 to 32 small letters and digits; ``ticket-sim`` allows more."""
    return f"saf{hashlib.sha256(run_id.encode()).hexdigest()[:20]}"


def tag(run_id: str) -> str:
    return f"[AUTOTEST:{run_id}]"


def read_jsonl(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        rows = [json.loads(line) for line in lines if line.strip()]
    except (OSError, ValueError) as exc:
        raise ValidationAdapterError(f"{path.name} cannot be read as JSON lines") from exc
    if not all(isinstance(row, dict) for row in rows):
        raise ValidationAdapterError(f"{path.name} holds something else than objects")
    return rows


def _at(start: datetime, offset_hours: Any) -> str:
    return stamp(start + timedelta(hours=float(offset_hours)))


def _entry(kind: str, body: str, created_at: str) -> dict[str, Any]:
    form = "html" if _HTML.match(body) else "text"
    return {"kind": kind, "body": body, "format": form, "created_at": created_at}


def _event(raw: Mapping[str, Any], start: datetime) -> dict[str, Any] | None:
    kind, target = str(raw["event_type"]), str(raw.get("to_value")).lower()
    name = _EVENTS.get(kind)
    if kind == "status_change":
        name = "closed" if target in ("closed", "resolved") else "reopened"
    if name is None:  # "created" is the ticket itself
        return None
    return {"name": name, "occurred_at": _at(start, raw["offset_hours"])}


def ticket_seed(
    case: Mapping[str, Any],
    run_id: str,
    start: datetime,
    *,
    priorities: Mapping[str, int],
    department: Callable[[str], int | None],
    title: str = "",
) -> dict[str, Any]:
    ticket = case["ticket"]
    created = _at(start, ticket.get("created_offset_hours", 0))
    contact = _SLUG.sub("-", str(case.get("contact_ref") or "contact").lower()).strip("-")
    entries = [_entry("client", str(ticket["body"]), created)]
    entries += [
        _entry(str(e["kind"]), str(e["body"]), _at(start, e["offset_hours"]))
        for e in case.get("thread") or []
    ]
    customer = {"email": f"{contact}@{run_id}.example.test", "name": f"Synthetic {contact}"}
    if case.get("organization_ref"):
        customer["organization"] = f"{run_id} {case['organization_ref']}"
    seed: dict[str, Any] = {
        "key": str(case["case_id"]),
        "subject": f"{title} {ticket['subject']}".strip(),
        "customer": customer,
        "created_at": created,
        "source": _SOURCES.get(str(ticket.get("channel")), "other"),
        "entries": entries,
        "events": [e for raw in case.get("audit_events") or [] if (e := _event(raw, start))],
    }
    priority = priorities.get(PRIORITIES.get(str(ticket.get("priority")).upper(), ""))
    scope = case.get("acl_scope")
    number = department(str(scope)) if scope else None
    seed |= {"priority_id": priority} if priority else {}
    return seed | ({"department_id": number} if number else {})


def article_seeds(rows: list[dict[str, Any]], start: datetime) -> list[dict[str, Any]]:
    """osTicket has no "deprecated" or "draft": such articles do not exist there."""
    return [
        {
            "key": str(row["id"]),
            "question": str(row["title"]),
            "answer": str(row.get("body") or row.get("content", "")),
            "visibility": "public" if row.get("visibility") == "public" else "internal",
            "updated_at": stamp(start),
        }
        for row in rows
        if row.get("status", "active") == "active"
    ]


def load_file(
    emulator: BridgeEmulator, data: Path | None, knowledge: Path | None
) -> dict[str, int]:
    """Fills an emulator from files; returns case id → ticket id."""
    from .test_endpoints import TestEndpoints

    desk, start = emulator.desk, now()
    names = {row["name"]: int(row["id"]) for row in desk.directory["priorities"]}
    ids: dict[str, int] = {}
    try:
        for case in read_jsonl(data):
            seed = ticket_seed(
                case, PRELOAD_RUN, start, priorities=names, department=desk.department
            )
            made = requests.SeedTicket.model_validate(seed)
            ids[made.key] = TestEndpoints(desk).add_ticket(made, None)
            if case.get("fault_injection"):
                emulator.ticket_faults[ids[made.key]] = [str(case["fault_injection"])]
        for raw in article_seeds(read_jsonl(knowledge), start):
            article = requests.SeedArticle.model_validate(raw)
            row = {**article.model_dump(), "category_id": 1, "run_id": None}
            row["answer"] = text.column(article.answer)
            desk.store.add("faq", row)
    except (KeyError, TypeError, ValueError, ValidationError) as exc:
        raise ValidationAdapterError(
            f"a case cannot be loaded into the emulator: {type(exc).__name__}"
        ) from None
    return ids
