"""How a draft gets from the agent to the customer. ``DirectRoute`` uses the connector alone;
``claude_route.py`` uses the MCP server and the core's approval."""

from __future__ import annotations

from collections.abc import Awaitable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from saf_adapter_sdk import (
    AdapterError,
    NotFoundError,
    ReplyContext,
    ReplyNotPossibleError,
    ReplyRequest,
    StaleContextError,
    WriteTimeoutUnknownOutcome,
)
from saf_testkit.results import Text

from acceptance.agent import Agent
from acceptance.stages import Result
from acceptance.stand import BaseStand
from saf_adapter_osticket.adapter import OsTicketAdapter
from ticket_set.checks import Conversation
from ticket_set.review import Review
from ticket_set.schema import Outcome, Reply

#: The helpdesk said no, and nothing was sent.
REFUSED = (StaleContextError, ReplyNotPossibleError, NotFoundError)
SENT = "it was sent"
#: The core's refusal when only a person may confirm the wording.
ONLY_A_PERSON = "doubtful_wording_needs_a_person"


@dataclass(frozen=True)
class Prepared:
    """What a step of the agent has led to: a draft that waits for approval, or the notes.
    ``problems``: there is no result, or the work was not done."""

    text: str = ""
    problems: tuple[str, ...] = ()
    #: The server decided otherwise than the ticket set, as written down in differences.yaml.
    differs: str = ""
    #: Not what the ticket set expects, but perhaps not wrong: a person must look.
    review: str = ""
    #: Accepted, but the core asks the approver to look at this wording.
    marks: str = ""
    #: Notes about earlier messages of the customer. A new message gets a note of its own.
    earlier_notes: int = 0
    #: What the route needs to approve exactly this draft.
    ticket: Any = None


@dataclass(frozen=True)
class Reading:
    """``ok`` only if a real reader has found nothing."""

    result: Result
    detail: str


class Route(Protocol):
    async def prepare(self, reply: Reply) -> Prepared: ...

    def stopped_by(self, events: Collection[str]) -> str:
        """The refusal that must follow when colleagues did this, or, if empty, the customer
        wrote, while the reply was waiting."""

    async def approve(self, prepared: Prepared) -> str:
        """``SENT``, or the reason why it was not sent."""

    async def finish(self, outcome: Outcome) -> Prepared:
        """Writes the notes."""


class Judge(Protocol):
    """Reads and checks what a model has done. A script needs none: it always takes the expected
    path."""

    #: What the sessions and the second reader have written, without secrets.
    texts: list[Text]

    async def read(self, reply: Reply, found: Review, talk: Conversation, text: str) -> Reading: ...

    async def read_notes(self, outcome: Outcome, talk: Conversation) -> Reading: ...

    def not_investigated(self, key: str) -> list[str]:
        """Over all sessions on this ticket."""

    def notes_written(self, key: str) -> int: ...


async def refusal_of(call: Awaitable[object]) -> AdapterError | None:
    """``None``: the helpdesk did it. Every other error than a refusal ends the scenario."""
    try:
        await call
    except REFUSED as refused:
        return refused
    return None


class DirectRoute:
    """The agent has only the reading key, the approver the action key."""

    def __init__(self, stand: BaseStand, agent: Agent) -> None:
        self.stand = stand
        self.agent = agent

    def stopped_by(self, events: Collection[str]) -> str:
        """A deleted ticket does not exist; after every other event the ticket has changed.
        The bridge looks at the state of the ticket before it compares versions."""
        if "close" in events:
            return "ticket_closed"
        return (NotFoundError if "delete" in events else StaleContextError).__name__

    async def prepare(self, reply: Reply) -> Prepared:
        ticket, reading = self.stand.ids[reply.ticket], self.stand.agent()
        text = self.agent.draft(await reading.get_ticket_bundle(ticket), reply)
        return Prepared(text, ticket=await reading.get_reply_context(ticket))

    async def approve(self, prepared: Prepared) -> str:
        request = _request(prepared.ticket, prepared.text)
        refused = await refusal_of(_send_once(self.stand.approver(), request))
        if isinstance(refused, ReplyNotPossibleError):
            return refused.reason
        return SENT if refused is None else type(refused).__name__

    async def finish(self, outcome: Outcome) -> Prepared:
        ticket = self.stand.ids[outcome.ticket]
        for index, text in enumerate(self.agent.notes(outcome)):
            mark = f"{self.stand.run_id}-{outcome.ticket}-note-{index}"
            await self.stand.agent().add_internal_note(ticket, text, mark)
        return Prepared()


async def _send_once(approver: OsTicketAdapter, request: ReplyRequest) -> None:
    """After a lost answer the reply is looked up, never sent again."""
    try:
        await approver.send_customer_reply(request)
    except WriteTimeoutUnknownOutcome:
        if await approver.find_customer_reply(request.lookup()) is None:
            raise


def _request(context: ReplyContext, text: str) -> ReplyRequest:
    """Exactly what was prepared: any change since then must stop it."""
    return ReplyRequest(
        ticket_id=context.ticket_id,
        thread_ref=context.thread_ref,
        recipient_ref=context.recipient_ref,
        text=text,
        after_message_ref=context.after_message_ref,
        expected_version=context.version_token,
        expected_context=context.context_token,
        correlation_id=f"saf-ot02-{context.ticket_id}-{context.after_message_ref}",
        not_after=datetime.now(UTC) + timedelta(minutes=2),
        test_only=True,
        own_notes=(),
    )
