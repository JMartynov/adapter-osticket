"""The bridge's answers (contract version 1). Unknown fields are ignored, as the contract asks; a
missing or wrong one makes the answer unusable instead of a guess."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from saf_adapter_sdk import TicketState, storable
from saf_adapter_sdk.models import AwareDatetime

Id = Annotated[int, Field(ge=1, strict=True)]
Channel = Literal["email", "web", "phone", "api", "other"]
BridgeField = Literal["status_id", "priority_id", "department_id", "staff_id", "team_id"]

#: osTicket fills these into the mail after a person has approved the text (contract, "Text").
TEMPLATE_VARIABLE = re.compile(r"%(\{|%7B)")


class Wire(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _storable_text(cls, data: object) -> object:
        return storable(data)


class Answer(Wire):
    ok: Literal[True]


class HealthCapabilities(Wire):
    notes: bool
    customer_replies: bool
    apply_fields: tuple[str, ...]
    hold_field: bool
    ticket_number_lookup: bool
    history: bool
    attachments: bool
    #: Contract 1.1. An older plugin does not send it.
    ticket_search: bool = False
    max_attachment_bytes: int
    unstorable_characters: tuple[
        tuple[
            Annotated[str, Field(pattern=r"^U\+[0-9A-F]{4,6}$")],
            Annotated[str, Field(pattern=r"^U\+[0-9A-F]{4,6}$")],
        ],
        ...,
    ]


class Health(Answer):
    contract: str = Field(pattern=r"^\d{1,4}\.\d{1,4}$")
    bridge_version: str
    osticket_version: str
    installation_id: str = Field(min_length=1)
    test_mode: bool
    key: Literal["reading", "action"]
    bot_staff_id: Id | None
    capabilities: HealthCapabilities
    warnings: tuple[str, ...]


class Change(Wire):
    ticket_id: Id
    changed_at: AwareDatetime
    version_token: str


class ChangePage(Answer):
    items: list[Change]
    next_cursor: str = Field(min_length=1)
    has_more: bool


class File(Wire):
    attachment_id: Id
    filename: str
    mime: str
    size_bytes: int = Field(ge=0)


class Actor(Wire):
    type: Literal["user", "staff", "system"]
    id: Id | None


class Entry(Wire):
    entry_id: Id
    kind: Literal["client", "staff", "internal_note"]
    channel: Channel
    author: Actor
    body: str
    body_truncated: bool
    created_at: AwareDatetime
    is_bot: bool
    correlation_id: str | None
    is_auto_reply: bool
    #: Contract 1.2. Not sent by an older plugin; a newer one may send a kind unknown here.
    auto_kind: str | None = None
    attachments: list[File]


class Related(Wire):
    ticket_id: Id
    relation: Literal["merged_into", "merged_from", "linked"]


class Ticket(Wire):
    ticket_id: Id
    number: str
    subject: str
    #: Contract 1.3, like every mark of this kind: an older plugin does not send it.
    subject_truncated: bool = False
    state: TicketState
    status_id: Id
    priority_id: Id | None
    department_id: Id
    topic_id: Id | None
    sla_id: Id | None
    due_at: AwareDatetime | None
    is_overdue: bool
    staff_id: Id | None
    team_id: Id | None
    is_on_hold: bool | None
    created_at: AwareDatetime
    changed_at: AwareDatetime
    version_token: str = Field(min_length=1)
    related: list[Related]
    related_omitted: int = Field(ge=0)
    #: Active ones; they get every public reply that staff write in osTicket.
    collaborator_count: int = Field(ge=0)
    custom_fields: dict[str, str]
    #: Contract 1.3. Names of the fields whose end is missing.
    custom_fields_truncated: frozenset[str] = frozenset()
    #: Contract 1.2. ``None``: an older plugin, which does not count them.
    fields_omitted: int | None = Field(default=None, ge=0)
    form_attachments: list[File]

    @property
    def is_text_missing(self) -> bool:
        return self.subject_truncated or bool(self.custom_fields_truncated)


class Customer(Wire):
    user_id: Id
    organization_id: Id | None
    is_vip: bool | None


class TicketDetail(Answer):
    ticket: Ticket
    customer: Customer
    entries: list[Entry]
    older_entries_omitted: int = Field(ge=0)


class EntryPage(Answer):
    version_token: str
    entries: list[Entry]
    has_more: bool


class TicketVersion(Answer):
    version_token: str = Field(min_length=1)


class Event(Wire):
    event_id: Id
    type: Literal[
        "status_change", "assignment_change", "department_transfer", "priority_change", "other"
    ]
    name: str
    field: str | None
    old_value: str | None
    new_value: str | None
    actor: Actor
    is_bot: bool
    occurred_at: AwareDatetime


class EventPage(Answer):
    events: list[Event]
    has_more: bool


class NoteMark(Wire):
    note_id: Id
    correlation_id: str
    created_at: AwareDatetime


class NoteMarks(Answer):
    notes: list[NoteMark]


class HistoryItem(Wire):
    ticket_id: Id
    number: str
    subject: str
    subject_truncated: bool = False
    state: TicketState
    status_id: Id
    same_customer: bool
    created_at: AwareDatetime
    changed_at: AwareDatetime


class TicketHistory(Answer):
    items: list[HistoryItem]
    has_more: bool


class Match(Wire):
    ticket_id: Id
    number: str


class TicketMatches(Answer):
    items: list[Match]


class ListedTicket(Wire):
    ticket_id: Id
    number: str
    subject: str
    subject_truncated: bool = False
    excerpt: str
    state: TicketState
    status_id: Id
    priority_id: Id | None
    department_id: Id
    staff_id: Id | None
    created_at: AwareDatetime
    last_contact_at: AwareDatetime


class SearchInfo(Wire):
    """Only with a search text."""

    fields: tuple[str, ...]
    is_index_complete: bool


class TicketList(Answer):
    items: list[ListedTicket]
    next_cursor: str | None
    search: SearchInfo | None


class CountedStatus(Wire):
    status_id: Id
    state: TicketState
    count: int = Field(ge=0)


class TicketCounts(Answer):
    counts: list[CountedStatus]


class Article(Wire):
    faq_id: Id
    category_id: Id
    question: str
    answer: str
    answer_truncated: bool = False
    visibility: Literal["public", "internal"]
    language: str
    updated_at: AwareDatetime


class KnowledgePage(Answer):
    items: list[Article]
    has_more: bool


class Template(Wire):
    template_id: Id
    title: str
    body: str
    body_truncated: bool = False
    department_id: Id | None
    language: str


class TemplatePage(Answer):
    items: list[Template]
    has_more: bool


class Named(Wire):
    id: Id
    name: str
    parent_id: Id | None = None


class Status(Named):
    state: TicketState


class StaffAccess(Wire):
    staff_id: Id
    department_ids: list[Id]
    assigned_only: bool


class Directory(Answer):
    departments: list[Named]
    teams: list[Named]
    topics: list[Named]
    statuses: list[Status]
    priorities: list[Named]
    sla_plans: list[Named]
    staff_access: list[StaffAccess]


class NoteResult(Answer):
    note_id: Id
    correlation_id: str
    already_existed: bool
    text_changed: bool
    new_version: str = Field(min_length=1)


class FieldValue(Wire):
    model_config = ConfigDict(populate_by_name=True)

    field: BridgeField
    from_: Id | None = Field(alias="from")
    to: Id


class MetadataResult(Answer):
    dry_run: bool
    changes: list[FieldValue]
    refused: tuple[str, ...]
    new_version: str = Field(min_length=1)
    #: By staff id, for the approver's screen only. The bridge fills it for the action key.
    staff_names: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)


class Display(Wire):
    """Personal data for the approver's screen. Never in a ``repr``."""

    recipient: str = Field(repr=False)
    sender: str = Field(repr=False)
    subject: str = Field(repr=False)


class ReplyContextAnswer(Answer):
    ticket_id: Id
    thread_id: Id
    channel: Channel
    recipient_id: Id
    version_token: str = Field(min_length=1)
    context_token: str = Field(min_length=1)
    after_entry_id: Id
    is_on_hold: bool
    test_mode: bool
    display: Display


class StoredReply(Wire):
    entry_id: Id
    thread_id: Id
    created_at: AwareDatetime
    delivery: Literal["unknown"]
    already_existed: bool
    crossed: bool
    text_changed: bool


class ReplyResult(StoredReply, Answer):
    pass


class ReplyLookupResult(Answer):
    reply: StoredReply | None


class CreatedObject(Wire):
    type: str
    id: Id
    key: str | None


class RunObjects(Answer):
    """Test endpoints only."""

    run_id: str
    objects: list[CreatedObject]


class RemovedRun(Answer):
    """Test endpoints only."""

    run_id: str
    removed: int = Field(ge=0)
    left: list[dict[str, Any]]


class TestHealth(Answer):
    """Test endpoints only."""

    __test__ = False
    test_mode: Literal[True]
