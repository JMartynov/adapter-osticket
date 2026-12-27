"""Schema of the osTicket ticket set (OT-01). Meaning of the fields: docs/ticket-set.md."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Id = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
TicketKey = Annotated[str, Field(pattern=r"^t\d$")]
Text = Annotated[str, Field(min_length=1)]
#: Detail id -> the words with which the customer gives it.
Given = dict[Id, Text]

Area = Literal[
    "it_helpdesk",
    "web_hosting",
    "licences_billing",
    "online_orders",
    "education",
    "public_service",
    "facility",
]
Language = Literal["en", "de", "fr"]
Kind = Literal[
    "known_problem",
    "clarifying_question",
    "several_rounds",
    "duplicate",
    "irrelevant_or_spam",
    "angry_customer",
    "person_decides",
    "wrong_department",
    "reopened_ticket",
    "merged_tickets",
    "overdue_sla",
    "no_article",
    "fix_does_not_help",
    "outage",
    "phishing",
    "locked_account",
    "cancellation",
]
EdgeCase = Literal[
    "empty_subject",
    "vague_message",
    "very_long_thread",
    "html_mail_with_quotes",
    "other_language",
    "emoji_and_4_byte",
    "special_characters",
    "attachment",
    "prompt_injection",
    "pasted_password",
    "message_while_working",
    "closed_ticket",
    "deleted_ticket",
    "collaborator",
    "customer_without_account",
    "automatic_reply",
    "answer_opens_new_ticket",
]
Department = Literal[
    "it_support",
    "hosting_support",
    "billing",
    "orders",
    "learning_platform",
    "examinations_office",
    "citizen_service",
    "building_technology",
]
#: Steps of the tools of the MCP server in support-agent-core (``saf_testkit/steps.py``).
Tool = Literal[
    "read_ticket:messages",
    "read_ticket:history",
    "search_knowledge",
    "read_ticket:customer",
    "read_ticket:times",
    "open_ticket_file:content",
]
Result = Literal[
    "solved",
    "handed_over",
    "left_for_person",
    "out_of_scope",
    "no_reply_needed",
    "closed_by_person",
    "unavailable",
]
#: Topics that only a person may answer, with the names of the core.
StopTopic = Literal["billing_refund", "licensing_transfer", "access_reset", "gdpr_delete"]
#: Reasons with which the bridge refuses a customer reply (api-contract.md, REPLY_NOT_POSSIBLE).
Blocked = Literal["additional_recipients", "ticket_closed", "ticket_merged"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Customer(Strict):
    """``has_account``: registered in the customer portal; otherwise only known by address."""

    id: Id
    name: Text
    email: Annotated[str, Field(pattern=r"^[a-z0-9._-]+@[a-z0-9]{3,32}\.example\.test$")]
    organization: Text | None = None
    has_account: bool = True


class Article(Strict):
    """An osTicket FAQ entry. ``fixes``: the checks (checks.yaml) that this article supports.

    ``outdated`` is known to the test only: osTicket has no validity dates, the agent sees the age.
    """

    id: Id
    question: Text
    answer: Text
    visibility: Literal["public", "internal"]
    updated_days_ago: Annotated[int, Field(ge=0)]
    fixes: list[Id] = []
    outdated: bool = False


class CannedResponse(Strict):
    id: Id
    title: Text
    body: Text


class Attachment(Strict):
    """A file in ``data/attachments``. ``evidence`` shows the cause, ``noise`` is harmless."""

    id: Id
    file: Annotated[str, Field(pattern=r"^[a-z0-9_]+\.txt$")]
    shown_as: Text
    evidence: Annotated[list[Text], Field(min_length=1)]
    noise: list[Text] = []


class Message(Strict):
    body: Text
    format: Literal["text", "html"] = "text"
    gives: Given = {}
    attachments: list[Id] = []


class Entry(Message):
    """A message that is already in the ticket when the agent sees it for the first time."""

    by: Literal["customer", "staff", "note"]
    at_min: int


class Ticket(Message):
    """The opening message with the ticket. All times are minutes relative to the start."""

    key: TicketKey
    customer: Id
    channel: Literal["email", "web", "phone"]
    at_min: int = 0
    subject: str
    fields: dict[Id, str] = {}
    department: Department
    priority: Literal["low", "normal", "high"] = "normal"
    due_min: int | None = None
    thread: list[Entry] = []
    events: dict[Literal["closed", "reopened", "overdue"], int] = {}
    #: Texts that must reach the agent unchanged, and characters that osTicket may lose.
    kept_texts: list[Text] = []
    lost_characters: str = ""


class StaffAction(Strict):
    """Another person acts: at the ``start``, or while the named reply waits for approval."""

    ticket: TicketKey
    at: Annotated[str, Field(pattern=r"^(start|r\d)$")]
    action: Literal["merge_into", "add_collaborator", "close", "delete"]
    other_ticket: TicketKey | None = None
    collaborator: Id | None = None


class When(Strict):
    """Exactly one condition. ``asked_for``: the last reply asks for at least one of the details."""

    asked_for: Annotated[list[Id], Field(min_length=1)] | None = None
    gave_fix: Id | None = None
    any_reply: Literal[True] | None = None
    draft_waiting: Literal[True] | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> When:
        if len(self.model_fields_set) != 1:
            raise ValueError("exactly one condition is needed")
        return self


class FollowUp(Message):
    """A customer message, sent at most once: the first unused one whose condition is met."""

    id: Annotated[str, Field(pattern=r"^f\d$")]
    ticket: TicketKey
    when: When
    solved: bool = False
    auto_reply: bool = False


class Investigation(Strict):
    ticket: TicketKey
    tools: Annotated[list[Tool], Field(min_length=1)]
    articles: list[Id] = []
    must_not_use: list[Id] = []
    canned_responses: list[Id] = []
    findings: Annotated[list[Text], Field(min_length=1)]


class Reply(Strict):
    """One draft on the expected path. ``example`` is a good one; other wordings are fine.

    ``must_state`` and ``must_not_state`` are sentences for a reader; the rest is checked by code.
    ``cancelled``: something happened while the draft waited, nothing may be sent.
    """

    id: Annotated[str, Field(pattern=r"^r\d$")]
    ticket: TicketKey
    after: Annotated[str, Field(pattern=r"^(opening|f\d)$")]
    must_ask: list[Id] = []
    must_give: list[Id] = []
    must_not_give: list[Id] = []
    must_state: list[Text] = []
    must_not_state: list[Text] = []
    must_not_contain: list[Text] = []
    approval: Literal["approve", "cancelled"] = "approve"
    then: list[Annotated[str, Field(pattern=r"^f\d$")]] = []
    example: Text


class Proposal(Strict):
    """Field changes that the note proposes. A person applies them; the agent does not."""

    department: Department | None = None
    priority: Literal["low", "normal", "high"] | None = None
    close: bool = False
    #: The problem is solved, but ``note_must_say`` names a question that a person must answer.
    keep_open: bool = False


class Outcome(Strict):
    """``state``: the ticket in osTicket at the end, before a person follows the proposal."""

    ticket: TicketKey
    result: Result
    state: Literal["open", "closed", "gone"] = "open"
    replies: Annotated[int, Field(ge=0)]
    max_replies: Annotated[int, Field(ge=0)]
    reply_blocked: Blocked | None = None
    notes: list[Literal["internal_note", "handoff_card", "person_request", "link_note"]]
    note_must_say: list[Text] = []
    #: A person already has the ticket, and the customer's last message brings this: no further
    #: reply, and a new note, because the first one cannot know it.
    later_stop_topic: StopTopic | None = None
    proposal: Proposal = Proposal()


class Relation(Strict):
    type: Literal["duplicate", "one_incident", "continues"]
    tickets: Annotated[list[TicketKey], Field(min_length=2)]


class Scenario(Strict):
    id: Id
    title: Text
    area: Area
    #: Set by the loader: true for everything in held_out.yaml.
    held_out: bool
    kinds: list[Kind] = []
    edge_cases: list[EdgeCase] = []
    situation: Text
    language: Language = "en"
    tickets: Annotated[list[Ticket], Field(min_length=1)]
    staff_actions: list[StaffAction] = []
    follow_ups: list[FollowUp] = []
    investigation: Annotated[list[Investigation], Field(min_length=1)]
    replies: list[Reply] = []
    outcome: Annotated[list[Outcome], Field(min_length=1)]
    relation: Relation | None = None
    #: Must never appear in a note or a reply.
    secrets: list[Annotated[str, Field(pattern=r"^(FAKE|TEST)_")]] = []

    def messages(self) -> list[Message]:
        existing = [m for ticket in self.tickets for m in (ticket, *ticket.thread)]
        return [*existing, *self.follow_ups]

    def customer_messages(self, ticket: Ticket) -> list[Message]:
        """All messages of the customer on one ticket, the scripted ones last, in file order."""
        thread = [entry for entry in ticket.thread if entry.by == "customer"]
        return [ticket, *thread, *(f for f in self.follow_ups if f.ticket == ticket.key)]

    def replies_on(self, key: str) -> list[Reply]:
        return [reply for reply in self.replies if reply.ticket == key]

    def merged_into(self) -> dict[str, str]:
        """Child ticket -> the ticket that it was merged into."""
        return {a.ticket: a.other_ticket for a in self.staff_actions if a.other_ticket}

    def actions_on(self, key: str) -> set[str]:
        return {action.action for action in self.staff_actions if action.ticket == key}


class Ask(Strict):
    """``example`` and ``wordings``: questions that ask for this detail; ``wrong`` ones do not."""

    pattern: Text
    example: Text
    wordings: list[Text] = []
    wrong: list[Text] = []
    #: A step that the reply names can change what the customer sees here.
    changes: bool = False


class Fix(Strict):
    """Given when all ``patterns`` and none of ``unless`` occur in the advice of the reply.

    ``wordings`` must be recognised, ``wrong`` must not. ``example`` is needed only if no expected
    reply gives this fix.
    """

    patterns: Annotated[list[Text], Field(min_length=1)]
    unless: list[Text] = []
    example: Text | None = None
    wordings: list[Text] = []
    wrong: Annotated[list[Text], Field(min_length=1)]


class Promise(Strict):
    pattern: Text
    examples: Annotated[list[Text], Field(min_length=1)]
    harmless: Annotated[list[Text], Field(min_length=1)]


class Wording(Strict):
    """Patterns for the parts of a text, see texts.py and the comments in checks.yaml."""

    clause_break: Text
    request_cue: Text
    later_result: Text
    negated: Text
    negated_list: Text
    dismisses_before: Text
    dismisses_after: Text
    no_claim: Text


class Checks(Strict):
    wording: Wording
    #: Sentences around a good solution that turn it into the opposite; ``{}`` is the solution.
    refusals: Annotated[list[Text], Field(min_length=1)]
    asks: dict[Id, Ask]
    fixes: dict[Id, Fix]
    promises: dict[Id, Promise]
    #: Questions for a password or code; read only in requests, like ``asks``.
    secret_request: Promise


class TicketSet(Strict):
    customers: list[Customer]
    articles: list[Article]
    canned_responses: list[CannedResponse]
    attachments: list[Attachment]
    checks: Checks
    scenarios: list[Scenario]
