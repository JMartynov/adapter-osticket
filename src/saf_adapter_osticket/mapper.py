"""The bridge's answers as canonical DTOs. Only fields named here cross the boundary."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from saf_adapter_sdk import (
    CanonicalAttachmentMeta,
    CanonicalAuditEvent,
    CanonicalDirectory,
    CanonicalKnowledgeItem,
    CanonicalTemplate,
    CanonicalTicketBundle,
    CanonicalTimelineEntry,
    DirectoryItem,
    RelatedTicket,
    TicketListItem,
    TicketSummary,
)
from saf_adapter_sdk.models import MAX_RELATED
from saf_adapter_sdk.search import MAX_EXCERPT

from . import wire
from .config import OsTicketSettings

#: Newest messages for the model. The rules read all, in ``untrimmed``.
MAX_SHOWN_ENTRIES = 200
MAX_ATTACHMENTS = 10  # the newest; each needs room in the capped bundle
MAX_CUSTOM_FIELDS = 20
CANNED_RESPONSE = "canned_response"  # contract 1.2: a ticket filter sent it
MAX_FIELD_CHARS = 200
#: Not a name osTicket allows for a field, so it cannot hide a real one.
OMITTED_FIELDS = "(filled form fields not shown)"
HOW_TO_SHOW = (
    "Open the ticket in osTicket to read them. To show such fields here, an administrator adds"
    ' their names to "Readable fields" (custom_fields) in the settings of the plugin AI Bridge.'
)
_MAX_NAME = 120
_EXTENSION = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}\Z")
#: Scope of a ticket whose department has none configured: nobody is a member of it.
NO_SCOPE = "osticket-department-without-scope"
CUT_BY_BRIDGE = "\n[This text is longer in osTicket. The end is missing here.]"
#: Contract 1.3. At the beginning, because the core shows a model only the first part of a long
#: text. osTicket itself has usually lost the end, so this does not send the reader there.
INCOMPLETE = "[Not complete: the end of this text is missing.]"


def ref(value: int | None) -> str | None:
    return None if value is None else str(value)


def actor_ref(actor: wire.Actor) -> str:
    """Customers and staff are numbered separately in osTicket, so a bare number would confuse
    customer 7 with staff member 7, for example the bot."""
    return actor.type if actor.id is None else f"{actor.type}:{actor.id}"


def visible(text: str) -> str:
    """One line without control, direction or other hidden characters: the sender chose it."""
    hidden = ("Cc", "Cf", "Cs")
    return " ".join("".join(" " if unicodedata.category(c) in hidden else c for c in text).split())


def marked(text: str, is_cut: bool, between: str = " ") -> str:
    return f"{INCOMPLETE}{between}{text}" if is_cut else text


def _subject(raw: wire.Ticket | wire.ListedTicket | wire.HistoryItem) -> str:
    return marked(raw.subject, raw.subject_truncated)


def file_name(name: str) -> str:
    return visible(name) or "unnamed file"


def _short_name(name: str) -> str:
    """A long name is left out, not cut: a cut could split a card number, and the core would not
    recognise the rest. The file extension stays."""
    if len(name) <= _MAX_NAME:
        return name
    ending = _EXTENSION.search(name)
    return f"long name, {len(name)} characters{ending[0] if ending else ''}"


def _short_file(file: CanonicalAttachmentMeta) -> CanonicalAttachmentMeta:
    return file.model_copy(update={"filename": _short_name(file.filename)})


def attachment(file: wire.File) -> CanonicalAttachmentMeta:
    mime = visible(file.mime)
    return CanonicalAttachmentMeta(
        attachment_id=str(file.attachment_id),
        filename=file_name(file.filename),
        mime=mime if 0 < len(mime) <= _MAX_NAME else "application/octet-stream",
        size_bytes=file.size_bytes,
    )


def _is_automatic(raw: wire.Entry) -> bool | None:
    """``None``: nobody can tell. A ticket filter's answer is stored like a colleague's reply; only
    contract 1.2 names it. Before that, a reply without a staff member can be one."""
    if raw.is_auto_reply or raw.auto_kind == CANNED_RESPONSE:
        return True
    is_named = "auto_kind" in raw.model_fields_set
    may_be_filter = not is_named and raw.kind == "staff" and raw.author.type == "system"
    return None if may_be_filter or raw.auto_kind is not None else False


def entry(raw: wire.Entry) -> CanonicalTimelineEntry:
    return CanonicalTimelineEntry(
        entry_id=str(raw.entry_id),
        kind=raw.kind,
        channel=raw.channel,
        author_ref=actor_ref(raw.author),
        body=raw.body + (CUT_BY_BRIDGE if raw.body_truncated else ""),
        created_at=raw.created_at,
        is_agent_action=raw.is_bot,
        correlation_id=raw.correlation_id if raw.is_bot else None,
        attachment_ids=[str(f.attachment_id) for f in raw.attachments],
        is_auto_reply=_is_automatic(raw),
        # As in ReplyRef; ignored by a core before adapter API 2.2.
        message_ref=None if raw.kind == "internal_note" else str(raw.entry_id),
    )


def timeline(entries: Iterable[wire.Entry]) -> list[wire.Entry]:
    """Oldest first. An edited entry has a new id and its old time, so ids alone are no order."""
    unique = {e.entry_id: e for e in entries}
    return sorted(unique.values(), key=lambda e: (e.created_at, e.entry_id))


def _newest(ordered: Sequence[wire.Entry]) -> list[wire.Entry]:
    """The entries with the highest ids, as the bridge counts them, in the given order."""
    ids = sorted(e.entry_id for e in ordered)[-MAX_SHOWN_ENTRIES:]
    return [e for e in ordered if e.entry_id >= ids[0]] if ids else []


def related(ticket: wire.Ticket) -> tuple[list[RelatedTicket], int]:
    """At most ``MAX_RELATED``, the ticket this one was merged into first; the rest is counted."""
    ordered = sorted(ticket.related, key=lambda r: r.relation != "merged_into")
    kept = [RelatedTicket(ticket_id=str(r.ticket_id), relation=r.relation) for r in ordered]
    return kept[:MAX_RELATED], ticket.related_omitted + len(kept[MAX_RELATED:])


def _recipients(ticket: wire.Ticket) -> int | None:
    """The owner and the collaborators. An answer to a merged ticket belongs to the other one; the
    bridge may have left out the relation that says so."""
    if ticket.related_omitted or any(r.relation == "merged_into" for r in ticket.related):
        return None
    return 1 + ticket.collaborator_count


def acl_scope(department_id: int, scopes: Mapping[str, str]) -> str | None:
    return scopes.get(str(department_id), NO_SCOPE) if scopes else None


def shown_related(
    bundle: CanonicalTicketBundle, merged: Mapping[str, wire.Ticket], scopes: Mapping[str, str]
) -> dict[str, Any]:
    """The bundle's fields about related tickets, merged ones with their numbers. With a table of
    scopes, a merged ticket of another scope or an unknown department is only counted: the reader
    may have no right to know which one it is."""

    def is_shown(ticket: RelatedTicket) -> bool:
        if not scopes or ticket.relation == "linked":
            return True
        other = merged.get(ticket.ticket_id)
        if other is None:
            return False
        scope = acl_scope(other.department_id, scopes)
        return scope != NO_SCOPE and scope == bundle.acl_scope

    numbers = {ticket_id: ticket.number for ticket_id, ticket in merged.items()}
    kept = [
        r.model_copy(update={"number": numbers.get(r.ticket_id)})
        for r in bundle.related
        if is_shown(r)
    ]
    hidden = len(bundle.related) - len(kept)
    return {
        "related": kept,
        "related_omitted": bundle.related_omitted + hidden,
        "is_merge_known": bundle.is_merge_known and not hidden,
    }


def _files(ticket: wire.Ticket, entries: Sequence[wire.Entry]) -> list[CanonicalAttachmentMeta]:
    """Files of form fields last: no entry names them (contract, "Two places for files")."""
    files = [attachment(f) for e in entries for f in e.attachments]
    files += [attachment(f) for f in ticket.form_attachments]
    return list({f.attachment_id: f for f in files}.values())


def _fields(ticket: wire.Ticket, form: Callable[[str], str] = str) -> dict[str, str]:
    """The number of fields left out comes first, so that it is never cut itself. ``form`` is
    applied to each value before its mark, so that the mark stays."""
    count = ticket.fields_omitted
    omitted = {OMITTED_FIELDS: form(f"{count}. {HOW_TO_SHOW}")} if count else {}
    cut = ticket.custom_fields_truncated
    return omitted | {n: marked(form(v), n in cut) for n, v in ticket.custom_fields.items()}


def customer_labels(ticket: wire.Ticket, labels: Mapping[str, str]) -> dict[str, str]:
    return {name: label for name, label in labels.items() if name in ticket.custom_fields}


def _short_fields(ticket: wire.Ticket) -> dict[str, str]:
    return {
        visible(name)[:MAX_FIELD_CHARS]: value
        for name, value in list(_fields(ticket, _short).items())[:MAX_CUSTOM_FIELDS]
    }


def _is_incomplete(
    ticket: wire.Ticket, entries: Sequence[wire.Entry], omitted: int, settings: OsTicketSettings
) -> bool:
    if omitted > 0 or ticket.is_text_missing or any(e.body_truncated for e in entries):
        return True
    return settings.omitted_fields == "person" and bool(ticket.fields_omitted)


def bundle(
    detail: wire.TicketDetail,
    entries: Sequence[wire.Entry],
    omitted: int,
    settings: OsTicketSettings,
) -> CanonicalTicketBundle:
    """The whole ticket goes into ``untrimmed`` when messages, files, names or fields are left out,
    so that the core's rules still see them."""
    ticket, ordered = detail.ticket, timeline(entries)
    links, links_omitted = related(ticket)
    files = _files(ticket, ordered)
    whole = CanonicalTicketBundle(
        ticket_id=str(ticket.ticket_id),
        number=ticket.number,
        subject=_subject(ticket),
        status_ref=str(ticket.status_id),
        priority_ref=ref(ticket.priority_id),
        group_ref=str(ticket.department_id),
        category_ref=ref(ticket.topic_id),
        sla_ref=ref(ticket.sla_id),
        is_overdue=ticket.is_overdue,
        assigned_staff_ref=ref(ticket.staff_id),
        assigned_team_ref=ref(ticket.team_id),
        requester_ref=str(detail.customer.user_id),
        organization_ref=ref(detail.customer.organization_id),
        acl_scope=acl_scope(ticket.department_id, settings.department_scopes),
        is_vip=detail.customer.is_vip is True,
        is_legal_or_billing_hold=ticket.is_on_hold is True,
        created_at=ticket.created_at,
        updated_at=ticket.changed_at,
        version_token=ticket.version_token,
        entries=[entry(e) for e in ordered],
        older_entries_omitted=omitted,
        is_source_incomplete=_is_incomplete(ticket, ordered, omitted, settings),
        attachments=files,
        custom_fields=_fields(ticket),
        customer_field_labels=customer_labels(ticket, settings.customer_fields),
        state=ticket.state,
        due_at=ticket.due_at,
        related=links,
        related_omitted=links_omitted,
        # A ticket that was left out could be a merged one.
        is_merge_known=links_omitted == 0,
        reply_recipients=_recipients(ticket),
    )
    newest = _newest(ordered)
    short = {
        "entries": [entry(e) for e in newest],
        "older_entries_omitted": omitted + len(ordered) - len(newest),
        "attachments": [_short_file(f) for f in _files(ticket, newest)[-MAX_ATTACHMENTS:]],
        "custom_fields": _short_fields(ticket),
    }
    if all(getattr(whole, name) == value for name, value in short.items()):
        return whole
    return whole.model_copy(update={**short, "untrimmed": whole})


def _short(value: str) -> str:
    """As a long file name: left out, not cut."""
    return value if len(value) <= MAX_FIELD_CHARS else f"(left out: {len(value)} characters)"


def audit_event(ticket_id: str, raw: wire.Event) -> CanonicalAuditEvent:
    return CanonicalAuditEvent(
        event_id=str(raw.event_id),
        ticket_id=ticket_id,
        event_type="group_transfer" if raw.type == "department_transfer" else raw.type,
        field=raw.field or raw.name,
        old_value=raw.old_value,
        new_value=raw.new_value,
        actor_ref=actor_ref(raw.actor),
        occurred_at=raw.occurred_at,
        is_agent_action=raw.is_bot,
    )


def language(code: str) -> str:
    """osTicket's ``en_US`` as ``en``."""
    return code.replace("-", "_").split("_")[0].lower() or "en"


def article(raw: wire.Article, internal_scope: str) -> CanonicalKnowledgeItem:
    """osTicket has no draft state, approval, dates or product version, so none is claimed."""
    return CanonicalKnowledgeItem(
        id=f"faq_{raw.faq_id}",
        source_type="article",
        title=raw.question,
        body=marked(raw.answer, raw.answer_truncated, "\n"),
        visibility=raw.visibility,
        acl_scope=None if raw.visibility == "public" else internal_scope,
        status="active",
        language=language(raw.language),
        knowledge_category_ref=str(raw.category_id),
        source_updated_at=raw.updated_at,
    )


def template(raw: wire.Template) -> CanonicalTemplate:
    return CanonicalTemplate(
        template_id=str(raw.template_id),
        title=raw.title,
        body=marked(raw.body, raw.body_truncated, "\n"),
        group_ref=ref(raw.department_id),
        language=language(raw.language),
    )


def directory(raw: wire.Directory) -> CanonicalDirectory:
    """A person who sees only assigned tickets has no access to a department as a whole."""

    def items(named: Iterable[wire.Named]) -> list[DirectoryItem]:
        return [
            DirectoryItem(ref=str(n.id), name=n.name, parent_ref=ref(n.parent_id)) for n in named
        ]

    return CanonicalDirectory(
        groups=items(raw.departments),
        teams=items(raw.teams),
        categories=items(raw.topics),
        statuses=items(raw.statuses),
        priorities=items(raw.priorities),
        slas=items(raw.sla_plans),
        staff_access={
            str(s.staff_id): [] if s.assigned_only else [str(d) for d in s.department_ids]
            for s in raw.staff_access
        },
    )


def list_item(raw: wire.ListedTicket, scopes: Mapping[str, str]) -> TicketListItem:
    """``updated_at`` is the last contact, by which the list is ordered (``search.py``)."""
    return TicketListItem(
        ticket_id=str(raw.ticket_id),
        number=raw.number,
        subject=_subject(raw),
        excerpt=raw.excerpt[:MAX_EXCERPT],
        status_ref=str(raw.status_id),
        state=raw.state,
        priority_ref=ref(raw.priority_id),
        assigned_staff_ref=ref(raw.staff_id),
        acl_scope=acl_scope(raw.department_id, scopes),
        created_at=raw.created_at,
        updated_at=raw.last_contact_at,
    )


def summary(
    raw: wire.HistoryItem, scope: str | None = None, *, is_scope_known: bool = True
) -> TicketSummary:
    return TicketSummary(
        ticket_id=str(raw.ticket_id),
        number=raw.number,
        subject=_subject(raw),
        status_ref=str(raw.status_id),
        state=raw.state,
        same_customer=raw.same_customer,
        acl_scope=scope,
        is_scope_known=is_scope_known,
        created_at=raw.created_at,
        updated_at=raw.changed_at,
    )
