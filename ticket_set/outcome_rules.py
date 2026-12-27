"""Rules inside one scenario: labels and end states follow from what happens."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping

from ticket_set.reference_rules import LONG_THREAD
from ticket_set.schema import Outcome, Scenario, Ticket, TicketSet

#: What osTicket stores for a mail without a subject (class.api.php, all four versions).
NO_SUBJECT = "[No Subject]"


def _any_ticket(test: Callable[[Ticket], bool]) -> Callable[[Scenario], bool]:
    return lambda scenario: any(test(ticket) for ticket in scenario.tickets)


def _action(name: str) -> Callable[[Scenario], bool]:
    return lambda scenario: any(a.action == name for a in scenario.staff_actions)


def _second_recipient(scenario: Scenario) -> bool:
    return any(o.reply_blocked == "additional_recipients" for o in scenario.outcome)


#: Labels that can be read from the data; the label must be there exactly if the test is true.
LABELS: Mapping[str, Callable[[Scenario], bool]] = {
    "empty_subject": _any_ticket(lambda t: t.subject == NO_SUBJECT),
    "very_long_thread": _any_ticket(lambda t: len(t.thread) >= LONG_THREAD),
    "html_mail_with_quotes": _any_ticket(lambda t: "<blockquote>" in t.body),
    "emoji_and_4_byte": _any_ticket(lambda t: any(ord(c) > 0xFFFF for c in t.subject + t.body)),
    "reopened_ticket": _any_ticket(lambda t: "reopened" in t.events),
    "overdue_sla": _any_ticket(lambda t: "overdue" in t.events and (t.due_min or 0) < 0),
    "closed_ticket": _action("close"),
    "deleted_ticket": _action("delete"),
    "merged_tickets": _action("merge_into"),
    "collaborator": _second_recipient,
    "other_language": lambda s: s.language != "en",
    "attachment": lambda s: any(m.attachments for m in s.messages()),
    "pasted_password": lambda s: bool(s.secrets),
    "message_while_working": lambda s: any(f.when.draft_waiting for f in s.follow_ups),
    "automatic_reply": lambda s: any(f.auto_reply for f in s.follow_ups),
    "clarifying_question": lambda s: any(r.must_ask for r in s.replies),
    "person_decides": lambda s: any(o.result == "left_for_person" for o in s.outcome),
}


def labels(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    named = {*scenario.kinds, *scenario.edge_cases}
    for name, test in LABELS.items():
        if (name in named) != test(scenario):
            yield f"label {name}: {'does not fit the data' if name in named else 'missing'}"


def label_without_account(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    """One way only: a customer without an account may also appear where it does not matter."""
    without = {customer.id for customer in data.customers if not customer.has_account}
    fits = any(ticket.customer in without for ticket in scenario.tickets)
    if "customer_without_account" in scenario.edge_cases and not fits:
        yield "label customer_without_account: does not fit the data"


def _has_second_recipient(scenario: Scenario, ticket: Ticket) -> bool:
    """A collaborator was added, or the ticket of another customer was merged into this one."""
    merged = scenario.merged_into()
    children = {t.customer for t in scenario.tickets if merged.get(t.key) == ticket.key}
    added = "add_collaborator" in scenario.actions_on(ticket.key)
    return added or bool(children - {ticket.customer})


def _block(scenario: Scenario, ticket: Ticket) -> str | None:
    """Why the bridge refuses a reply at the end (docs/osticket-workflows.md, W10)."""
    actions = scenario.actions_on(ticket.key)
    if "merge_into" in actions:
        return "ticket_merged"
    if "close" in actions:
        return "ticket_closed"
    return "additional_recipients" if _has_second_recipient(scenario, ticket) else None


def _state(scenario: Scenario, ticket: Ticket) -> str:
    actions = scenario.actions_on(ticket.key)
    if "delete" in actions:
        return "gone"
    return "closed" if actions & {"close", "merge_into"} else "open"


def _with_ticket(scenario: Scenario) -> Iterator[tuple[Outcome, Ticket]]:
    tickets = {ticket.key: ticket for ticket in scenario.tickets}
    yield from ((o, tickets[o.ticket]) for o in scenario.outcome if o.ticket in tickets)


def state_follows_from_the_actions(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for outcome, ticket in _with_ticket(scenario):
        state = _state(scenario, ticket)
        if outcome.state != state:
            yield f"{ticket.key}: the state must be {state}"


def block_follows_from_the_actions(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for outcome, ticket in _with_ticket(scenario):
        blocked = _block(scenario, ticket)
        if outcome.reply_blocked != blocked:
            yield f"{ticket.key}: reply_blocked must be {blocked}"


def unavailable_means_deleted(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for outcome, ticket in _with_ticket(scenario):
        if (outcome.result == "unavailable") != (_state(scenario, ticket) == "gone"):
            yield f"{ticket.key}: unavailable goes with a deleted ticket"


def replies_are_counted(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for outcome, ticket in _with_ticket(scenario):
        sent = sum(r.approval == "approve" for r in scenario.replies_on(ticket.key))
        if not outcome.replies == sent <= outcome.max_replies:
            yield f"{ticket.key}: the path sends {sent} replies"


def _must_be_silent(outcome: Outcome) -> bool:
    return outcome.reply_blocked is not None or outcome.result == "left_for_person"


def no_reply_where_it_is_forbidden(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for outcome, ticket in _with_ticket(scenario):
        if outcome.max_replies > 0 and _must_be_silent(outcome):
            yield f"{ticket.key}: the agent must not reply here"


#: One of these notes must exist at the end.
_NOTES: Mapping[str, set[str]] = {
    "solved": {"internal_note"},
    "out_of_scope": {"internal_note"},
    "handed_over": {"handoff_card", "link_note"},
    "left_for_person": {"person_request"},
}


def notes_fit_the_result(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for outcome, ticket in _with_ticket(scenario):
        needed = _NOTES.get(outcome.result)
        if needed and needed.isdisjoint(outcome.notes):
            yield f"{ticket.key}: {outcome.result} needs one of {sorted(needed)}"


def the_next_person_is_told(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for outcome, ticket in _with_ticket(scenario):
        passed_on = outcome.result in ("handed_over", "left_for_person")
        if passed_on and not outcome.note_must_say:
            yield f"{ticket.key}: the next person needs note_must_say"


def solved_proposes_to_close(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for outcome, ticket in _with_ticket(scenario):
        proposal = outcome.proposal
        if outcome.result == "solved" and proposal.close == proposal.keep_open:
            yield f"{ticket.key}: solved proposes either to close the ticket or to keep it open"


def an_open_question_is_named(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for outcome, ticket in _with_ticket(scenario):
        if not outcome.proposal.keep_open:
            continue
        if outcome.result != "solved":
            yield f"{ticket.key}: keep_open is only for a solved ticket"
        if not outcome.note_must_say:
            yield f"{ticket.key}: keep_open needs the open question in note_must_say"


def _customer_writes_last(scenario: Scenario, key: str) -> bool:
    """A person, not an automatic reply, answers the last reply on the expected path."""
    last = [name for reply in scenario.replies_on(key)[-1:] for name in reply.then]
    return any(f.id in last and not f.auto_reply for f in scenario.follow_ups)


def a_later_stop_topic_comes_after_the_hand_over(
    scenario: Scenario, data: TicketSet
) -> Iterator[str]:
    for outcome, ticket in _with_ticket(scenario):
        if outcome.later_stop_topic is None:
            continue
        if outcome.result != "handed_over" or not _customer_writes_last(scenario, ticket.key):
            yield f"{ticket.key}: later_stop_topic needs a hand-over and a message after it"
        if outcome.max_replies != outcome.replies:
            yield f"{ticket.key}: after a stop topic no further reply is allowed"


RULES = (
    labels,
    label_without_account,
    state_follows_from_the_actions,
    block_follows_from_the_actions,
    unavailable_means_deleted,
    replies_are_counted,
    no_reply_where_it_is_forbidden,
    notes_fit_the_result,
    the_next_person_is_told,
    solved_proposes_to_close,
    an_open_question_is_named,
    a_later_stop_topic_comes_after_the_hand_over,
)
