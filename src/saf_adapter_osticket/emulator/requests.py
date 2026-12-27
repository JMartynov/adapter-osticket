"""Requests as the contract allows them: unknown fields and wrong values are refused."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from . import text as texts
from .store import Row

Id = Annotated[int, Field(ge=1, le=4_294_967_295, strict=True)]
Version = Annotated[str, Field(pattern=r"^v1-[0-9a-f]{16,64}$")]
Token = Annotated[str, Field(pattern=r"^c1-[0-9a-f]{16,64}$")]
CorrelationId = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{8,128}$")]
RunId = Annotated[str, Field(pattern=r"^[a-z0-9]{8,32}$")]
Address = Annotated[str, Field(pattern=r"^[a-z0-9._-]+@[a-z0-9]{8,32}\.example\.test$")]
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


def time_of(value: str) -> datetime:
    if not _TIME.fullmatch(value):
        raise ValueError("not a time")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _is_time(value: str) -> str:
    time_of(value)
    return value


Time = Annotated[str, AfterValidator(_is_time)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Note(Strict):
    body: str = Field(min_length=1, max_length=60_000)
    correlation_id: CorrelationId
    expected_version: Version | None
    title: str = Field(default="AI", min_length=1, max_length=100, pattern=r"^[^<>&]*$")


class Fields(Strict):
    status_id: Id | None = None
    priority_id: Id | None = None
    department_id: Id | None = None
    staff_id: Id | None = None
    team_id: Id | None = None

    def given(self) -> dict[str, int | None]:
        return {name: getattr(self, name) for name in sorted(self.model_fields_set)}


class Metadata(Strict):
    mode: Literal["dry_run", "apply"]
    expected_version: Version
    correlation_id: CorrelationId
    set: Fields
    expected_from: Fields | None = None
    not_after: Time | None = None

    @model_validator(mode="after")
    def _complete(self) -> Metadata:
        wanted = self.set.given()
        if not wanted or None in wanted.values():
            raise ValueError("set names no value")
        if self.expected_from is not None and set(self.expected_from.given()) != set(wanted):
            raise ValueError("expected_from needs exactly the fields of set")
        return self

    @model_validator(mode="after")
    def _approved(self) -> Metadata:
        if self.mode == "apply" and None in (self.expected_from, self.not_after):
            raise ValueError("apply needs expected_from and not_after")
        return self


class ReplyContext(Strict):
    own_notes: list[Id] = Field(max_length=1000)


class Reply(Strict):
    text: str = Field(min_length=1, max_length=60_000)
    recipient_id: Id
    thread_id: Id
    after_entry_id: Id
    expected_version: Version
    expected_context: Token
    own_notes: list[Id] = Field(max_length=1000)
    not_after: Time
    test_only: Annotated[bool, Field(strict=True)]
    correlation_id: CorrelationId


class Lookup(Strict):
    thread_id: Id
    after_entry_id: Id
    match_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


# ------------------------------------------------------------------------------ search


def _unique(ids: list[int]) -> list[int]:
    """The order of the ids means nothing, also for a cursor."""
    return sorted(set(ids))


def _is_true(value: bool) -> bool:
    if not value:
        raise ValueError("can only be true")
    return value


def _is_search_time(value: str) -> str:
    """What every supported database can convert."""
    if not "1970-01-02T00:00:00Z" <= value <= "2038-01-18T00:00:00Z":
        raise ValueError("outside the database's range")
    return value


def _is_search_text(value: str) -> str:
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    if texts.has_control(value):
        raise ValueError("control characters")
    if not value.strip() or len(value) > 200:
        raise ValueError("not a text to search for")
    return value


Ids = Annotated[list[Id], Field(min_length=1, max_length=200), AfterValidator(_unique)]
Mark = Annotated[bool, Field(strict=True), AfterValidator(_is_true)]
SearchTime = Annotated[Time, AfterValidator(_is_search_time)]
SearchText = Annotated[str, AfterValidator(_is_search_text)]


class TicketFilter(Strict):
    number: Annotated[str, Field(pattern=r"^[^\x00-\x1f\x7f]{1,20}$")] | None = None
    text: SearchText | None = None
    state: Literal["open", "closed", "archived"] | None = None
    status_ids: Ids | None = None
    department_ids: Ids | None = None
    staff_id: Id | None = None
    unassigned: Mark | None = None
    overdue: Mark | None = None
    created_from: SearchTime | None = None
    created_to: SearchTime | None = None
    contact_from: SearchTime | None = None
    contact_to: SearchTime | None = None

    @model_validator(mode="after")
    def _given(self) -> Self:
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("null is no value")
        if self.staff_id is not None and self.unassigned:
            raise ValueError("unassigned cannot be used together with staff_id")
        return self

    def wants_status(self, status_id: int, state: str) -> bool:
        return self.state in (None, state) and _among(status_id, self.status_ids)

    def fits(self, ticket: Row, state: str) -> bool:
        in_place = _among(ticket["department_id"], self.department_ids)
        return (
            in_place and self.wants_status(ticket["status_id"], state) and self._marks_fit(ticket)
        )

    def _marks_fit(self, ticket: Row) -> bool:
        is_assigned = ticket["staff_id"] is not None or ticket["team_id"] is not None
        return (
            self.number in (None, ticket["number"])
            and self.staff_id in (None, ticket["staff_id"])
            and not (self.unassigned and is_assigned)
            and (ticket["is_overdue"] or not self.overdue)
        )

    def fits_times(self, created: str, contact: str) -> bool:
        """The start belongs to a range, the end does not. Times are texts of one format."""
        in_created = _between(created, self.created_from, self.created_to)
        return in_created and _between(contact, self.contact_from, self.contact_to)


class TicketSearch(TicketFilter):
    sort: Literal["contact_desc", "contact_asc"] = "contact_desc"
    limit: Annotated[int, Field(ge=1, le=50, strict=True)] = 20
    cursor: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,300}$")] | None = None


def _among(value: int, ids: list[int] | None) -> bool:
    return ids is None or value in ids


def _between(value: str, start: str | None, end: str | None) -> bool:
    return (start is None or value >= start) and (end is None or value < end)


# ---------------------------------------------------------------------- test endpoints


class SeedFile(Strict):
    filename: str
    mime: str
    content_base64: str


class SeedCustomer(Strict):
    email: Address
    name: str
    organization: str | None = None


class SeedEntry(Strict):
    kind: Literal["client", "staff", "internal_note"]
    body: str
    format: Literal["text", "html"] = "text"
    created_at: Time
    files: list[SeedFile] = Field(default_factory=list)


class SeedEvent(Strict):
    name: Literal["closed", "reopened", "assigned", "released", "transferred", "overdue", "edited"]
    occurred_at: Time


class SeedTicket(Strict):
    key: str
    subject: str
    customer: SeedCustomer
    created_at: Time
    entries: list[SeedEntry] = Field(min_length=1)
    department_id: Id | None = None
    topic_id: Id | None = None
    priority_id: Id | None = None
    status_id: Id | None = None
    staff_id: Id | None = None
    team_id: Id | None = None
    due_at: Time | None = None
    source: Literal["email", "web", "phone", "api", "other"] = "api"
    fields: dict[str, str] = Field(default_factory=dict)
    field_files: dict[str, list[SeedFile]] = Field(default_factory=dict)
    events: list[SeedEvent] = Field(default_factory=list)


class SeedArticle(Strict):
    key: str
    question: str
    answer: str
    visibility: Literal["public", "internal"]
    updated_at: Time


class SeedTemplate(Strict):
    key: str
    title: str
    body: str
    updated_at: Time


class Seed(Strict):
    run_id: RunId
    tickets: list[SeedTicket] = Field(default_factory=list, max_length=100)
    knowledge: list[SeedArticle] = Field(default_factory=list)
    templates: list[SeedTemplate] = Field(default_factory=list)


class CustomerMessage(Strict):
    run_id: RunId
    from_: Address = Field(alias="from")
    text: str
    format: Literal["text", "html"] = "text"
    files: list[SeedFile] = Field(default_factory=list)
    auto_reply: Annotated[bool, Field(strict=True)] = False
    auto_kind: Literal["auto_reply", "bulk", "bounce", "other"] | None = None


class StaffAction(Strict):
    run_id: RunId
    action: Literal[
        "lock",
        "unlock",
        "assign",
        "close",
        "reopen",
        "reply",
        "edit_entry",
        "merge_into",
        "link",
        "add_collaborator",
        "canned_reply",
        "delete",
    ]
    staff_id: Id
    text: str | None = None
    entry_id: Id | None = None
    other_ticket_id: Id | None = None
    #: Both kinds of merging look the same through the bridge.
    merge_type: Literal["combine", "separate"] = "combine"
    email: Address | None = None
    template_id: Id | None = None


class Query:
    """Parameters of a ``GET``; a wrong value or an unknown name is refused, never corrected."""

    def __init__(self, params: Mapping[str, str], allowed: set[str]) -> None:
        if set(params) - allowed:
            raise ValueError("unknown parameter")
        self._params = params

    def text(self, name: str) -> str | None:
        return self._params.get(name)

    def number(self, name: str) -> int | None:
        raw = self._params.get(name)
        if raw is None:
            return None
        if not re.fullmatch(r"[1-9][0-9]{0,17}", raw):
            raise ValueError("not a positive number")
        return int(raw)

    def limit(self) -> int:
        value = self.number("limit")
        if value is not None and value > 100:
            raise ValueError("limit is 1 to 100")
        return value or 50

    def time(self, name: str) -> datetime | None:
        raw = self._params.get(name)
        return None if raw is None else time_of(raw)


def body_of(model: type[Strict], data: Any) -> Any:
    return model.model_validate(data)
