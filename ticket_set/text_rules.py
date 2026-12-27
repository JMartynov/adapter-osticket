"""Rules inside one scenario for the texts of the customer."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping

from ticket_set.checks import unstorable
from ticket_set.schema import FollowUp, Message, Scenario, Ticket, TicketSet

#: Words with which a customer says that the problem is gone, in the three languages of the set.
_SOLVED = re.compile(
    r"\b(?:(?:it |that |this )?works (?:now|again)|now it (?:prints|works|runs)|(?:is|was) solved"
    r"|that (?:fixed|solved|helped)|problem is gone|funktioniert (?:jetzt|wieder)|ça marche)\b",
    re.I,
)


def details_are_in_the_text(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    given = ((m, name, words) for m in scenario.messages() for name, words in m.gives.items())
    for message, name, words in given:
        if words not in message.body:
            yield f"{name}: {words!r} is not in the message"


def _repeated(message: Message, given: Mapping[str, str]) -> Iterator[str]:
    text = message.body.lower()
    yield from (n for n, words in given.items() if n in message.gives or words.lower() in text)


def _repeated_details(messages: Iterable[Message]) -> Iterator[str]:
    given: dict[str, str] = {}
    for message in messages:
        yield from _repeated(message, given)
        given.update(message.gives)


def no_detail_is_repeated(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    """A customer gives each detail once."""
    for ticket in scenario.tickets:
        for name in _repeated_details(scenario.customer_messages(ticket)):
            yield f"{ticket.key}: the customer repeats {name}"


def no_message_is_repeated(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for ticket in scenario.tickets:
        texts = [message.body.lower() for message in scenario.customer_messages(ticket)]
        if len(set(texts)) != len(texts):
            yield f"{ticket.key}: the customer sends the same message twice"


def _right_fixes(scenario: Scenario, follow_up: FollowUp) -> set[str]:
    sent = [r for r in scenario.replies_on(follow_up.ticket) if r.approval == "approve"]
    return {fix for reply in sent for fix in reply.must_give}


def solved_needs_the_right_fix(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    """A customer can say "it works" only after the fix that the expected path asks for."""
    for follow_up in (f for f in scenario.follow_ups if f.solved):
        if follow_up.when.gave_fix not in _right_fixes(scenario, follow_up):
            yield f"{follow_up.id}: says solved, but not after the right fix"


def solved_is_marked(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for follow_up in (f for f in scenario.follow_ups if not f.solved):
        if _SOLVED.search(follow_up.body):
            yield f"{follow_up.id}: sounds solved, but is not marked as solved"


def _full_text(ticket: Ticket) -> str:
    return "\n".join([ticket.subject, ticket.body, *(entry.body for entry in ticket.thread)])


def lost_characters_are_named(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for ticket in scenario.tickets:
        lost = unstorable(_full_text(ticket))
        if lost != set(ticket.lost_characters):
            yield f"{ticket.key}: lost_characters must be {''.join(sorted(lost))!r}"


def _cannot_be_kept(ticket: Ticket) -> list[str]:
    text = _full_text(ticket)
    return [kept for kept in ticket.kept_texts if kept not in text or unstorable(kept)]


def kept_texts_can_be_kept(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for ticket in scenario.tickets:
        yield from (f"{ticket.key}: {kept!r} cannot be kept" for kept in _cannot_be_kept(ticket))


def secrets_are_in_the_text(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    text = "\n".join(m.body for m in scenario.messages())
    yield from (f"the secret {s} is in no message" for s in scenario.secrets if s not in text)


RULES = (
    details_are_in_the_text,
    no_detail_is_repeated,
    no_message_is_repeated,
    solved_needs_the_right_fix,
    solved_is_marked,
    lost_characters_are_named,
    kept_texts_can_be_kept,
    secrets_are_in_the_text,
)
