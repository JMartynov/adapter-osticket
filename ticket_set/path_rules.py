"""Rules for the conversation: the expected path works, every customer message can be reached."""

from __future__ import annotations

from collections.abc import Iterator

from ticket_set.checks import Conversation, next_follow_up, reply_problems
from ticket_set.schema import Checks, FollowUp, Reply, Scenario, Ticket, TicketSet

NEUTRAL = "Hello, thank you for your message."


def _answers(scenario: Scenario, reply: Reply, used: list[str], checks: Checks) -> Iterator[str]:
    """Sends the example reply; the customer must answer with the messages in ``then``."""
    text = None if reply.approval == "cancelled" else reply.example
    for expected in reply.then:
        found = next_follow_up(Conversation(scenario, reply.ticket, used), text, checks)
        if found is None or found.id != expected:
            yield f"{reply.id}: leads to {found.id if found else 'nothing'}, not to {expected}"
        used.append(expected)


def _played(scenario: Scenario) -> Iterator[tuple[Ticket, Reply, list[str]]]:
    """Every reply of the expected path with the follow-ups that were sent before it."""
    for ticket in scenario.tickets:
        used: list[str] = []
        for reply in scenario.replies_on(ticket.key):
            yield ticket, reply, [*used]
            used += reply.then


def replies_continue_the_conversation(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for _, reply, used in _played(scenario):
        if reply.after != ["opening", *used][-1]:
            yield f"{reply.id}: does not continue the conversation"


def replies_have_an_expectation(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for reply in scenario.replies:
        if not any((reply.must_ask, reply.must_give, reply.must_state)):
            yield f"{reply.id}: accepts any text"


def examples_are_good_replies(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for ticket, reply, used in _played(scenario):
        conversation = Conversation(scenario, ticket.key, used)
        wrong = reply_problems(reply.example, reply, conversation, data.checks)
        yield from (f"{reply.id}: example {problem}" for problem in wrong)


def examples_lead_to_the_next_message(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for _, reply, used in _played(scenario):
        yield from _answers(scenario, reply, used, data.checks)


def _last_message(scenario: Scenario, ticket: Ticket) -> str | None:
    sent = [name for reply in scenario.replies_on(ticket.key) for name in reply.then]
    return sent[-1] if sent else None


def _is_solved(scenario: Scenario, ticket: Ticket) -> bool:
    return any(o.result == "solved" for o in scenario.outcome if o.ticket == ticket.key)


def solved_is_confirmed(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    confirming = {f.id for f in scenario.follow_ups if f.solved}
    for ticket in scenario.tickets:
        confirmed = _last_message(scenario, ticket) in confirming
        if confirmed != _is_solved(scenario, ticket):
            yield f"{ticket.key}: solved needs a customer who confirms it, and the other way round"


def _while_waiting(scenario: Scenario) -> set[str]:
    """The replies during which another person acts."""
    return {action.at for action in scenario.staff_actions} - {"start"}


def staff_actions_name_a_reply(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    unknown = _while_waiting(scenario) - {reply.id for reply in scenario.replies}
    yield from (f"unknown reply {name}" for name in sorted(unknown))


def cancelled_drafts(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    """A draft is cancelled exactly if the customer or another person acts while it waits."""
    messages = {f.id for f in scenario.follow_ups if f.when.draft_waiting}
    staff = _while_waiting(scenario)
    for reply in scenario.replies:
        event = reply.id in staff or not messages.isdisjoint(reply.then)
        if (reply.approval == "cancelled") != event:
            yield f"{reply.id}: cancelled goes with an event while the draft waits"


def _question(detail: str, data: TicketSet) -> str:
    ask = data.checks.asks.get(detail)
    return ask.example if ask else NEUTRAL


def _solution(scenario: Scenario, fix: str) -> str:
    texts = (reply.example for reply in scenario.replies if fix in reply.must_give)
    return next(texts, NEUTRAL)


def _text_for(scenario: Scenario, follow_up: FollowUp, data: TicketSet) -> str | None:
    """A reply that meets the condition, taken from the examples."""
    when = follow_up.when
    if when.asked_for:
        return _question(when.asked_for[0], data)
    if when.gave_fix:
        return _solution(scenario, when.gave_fix)
    return None if when.draft_waiting else NEUTRAL


def _reachable(scenario: Scenario, index: int, data: TicketSet) -> bool:
    """Automatic replies come first by nature; no other earlier message may be in the way."""
    follow_up, earlier = scenario.follow_ups[index], scenario.follow_ups[:index]
    shortened = scenario.model_copy(update={"follow_ups": [*earlier, follow_up]})
    used = [f.id for f in earlier if f.auto_reply]
    conversation = Conversation(shortened, follow_up.ticket, used)
    return (
        next_follow_up(conversation, _text_for(scenario, follow_up, data), data.checks) == follow_up
    )


def every_message_is_reachable(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for index, follow_up in enumerate(scenario.follow_ups):
        if not _reachable(scenario, index, data):
            yield f"{follow_up.id}: can never be sent"


def questions_are_answered(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for follow_up in scenario.follow_ups:
        asked = follow_up.when.asked_for
        if asked and follow_up.gives.keys().isdisjoint(asked):
            yield f"{follow_up.id}: does not answer the question"


def _twice(ids: list[str]) -> Iterator[str]:
    yield from (f"{name}: used twice" for name in sorted({i for i in ids if ids.count(i) > 1}))


def unique_ids(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    yield from _twice([follow_up.id for follow_up in scenario.follow_ups])
    yield from _twice([reply.id for reply in scenario.replies])


RULES = (
    unique_ids,
    replies_continue_the_conversation,
    replies_have_an_expectation,
    examples_are_good_replies,
    examples_lead_to_the_next_message,
    solved_is_confirmed,
    staff_actions_name_a_reply,
    cancelled_drafts,
    every_message_is_reachable,
    questions_are_answered,
)
