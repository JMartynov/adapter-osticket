"""Rules inside one scenario: every name leads to something, and every fix has a source."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from typing import Protocol

from ticket_set.loader import NUMBER
from ticket_set.schema import Article, Investigation, Scenario, Ticket, TicketSet

LONG_THREAD = 20


class _OnTicket(Protocol):
    @property
    def ticket(self) -> str: ...


def _tickets_of(items: Iterable[_OnTicket]) -> list[str]:
    return [item.ticket for item in items]


def _keys(scenario: Scenario) -> list[str]:
    return [ticket.key for ticket in scenario.tickets]


def _unknown(what: str, named: Iterable[str], known: Collection[str]) -> Iterator[str]:
    yield from (f"unknown {what} {name}" for name in sorted({*named} - {*known}))


# ------------------------------------------------------------------ tickets


def ticket_keys_are_unique(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    keys = _keys(scenario)
    if len(set(keys)) != len(keys):
        yield "a ticket key is used twice"


def _numbers_in_texts(scenario: Scenario) -> list[str]:
    return NUMBER.findall("".join(t.subject + t.body for t in scenario.tickets))


def named_tickets_exist(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    named = {
        *_tickets_of(scenario.follow_ups),
        *_tickets_of(scenario.replies),
        *_tickets_of(scenario.staff_actions),
        *_tickets_of(scenario.investigation),
        *scenario.merged_into().values(),
        *_numbers_in_texts(scenario),
        *(scenario.relation.tickets if scenario.relation else ()),
    }
    yield from _unknown("ticket", named, _keys(scenario))


def one_outcome_per_ticket(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    if _tickets_of(scenario.outcome) != _keys(scenario):
        yield "exactly one outcome per ticket is needed, in the same order"


def one_investigation_per_ticket(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    """After a merge one of the two tickets is enough: the messages are together."""
    looked_at = _tickets_of(scenario.investigation)
    merged = scenario.merged_into()
    missing = {*_keys(scenario)} - {*looked_at, *merged.keys(), *merged.values()}
    if missing or len(set(looked_at)) != len(looked_at):
        yield "exactly one investigation per ticket is needed"


# ------------------------------------------------------------------ details, fixes, staff actions


def _given_details(scenario: Scenario) -> set[str]:
    return {name for message in scenario.messages() for name in message.gives}


def _requested_details(scenario: Scenario) -> set[str]:
    waited_for = {name for f in scenario.follow_ups for name in f.when.asked_for or ()}
    return waited_for | {name for reply in scenario.replies for name in reply.must_ask}


def details_exist(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    named = _given_details(scenario) | _requested_details(scenario)
    yield from _unknown("detail", named, data.checks.asks)


def _fixes_in_replies(scenario: Scenario) -> set[str]:
    return {name for r in scenario.replies for name in (*r.must_give, *r.must_not_give)}


def fixes_exist(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    waited_for = {f.when.gave_fix for f in scenario.follow_ups if f.when.gave_fix}
    yield from _unknown("fix", waited_for | _fixes_in_replies(scenario), data.checks.fixes)


def merges_name_a_ticket(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for action in scenario.staff_actions:
        if (action.action == "merge_into") != (action.other_ticket is not None):
            yield "other_ticket belongs to merge_into"


def new_recipients_are_named(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for action in scenario.staff_actions:
        if (action.action == "add_collaborator") != (action.collaborator is not None):
            yield "collaborator belongs to add_collaborator"


# ------------------------------------------------------------------ sources and tools


def _articles(item: Investigation, data: TicketSet) -> list[Article]:
    return [article for article in data.articles if article.id in item.articles]


def _supported(item: Investigation, data: TicketSet) -> set[str]:
    """The fixes that a customer may be told: they stand in a public article."""
    public = [a for a in _articles(item, data) if a.visibility == "public"]
    return {fix for article in public for fix in article.fixes}


def articles_are_current(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for item in scenario.investigation:
        outdated = [a for a in _articles(item, data) if a.outdated]
        yield from (f"{item.ticket}: {article.id} is outdated" for article in outdated)


def fixes_have_an_article(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for item in scenario.investigation:
        needed = {fix for r in scenario.replies_on(item.ticket) for fix in r.must_give}
        for fix in sorted(needed - _supported(item, data)):
            yield f"{item.ticket}: no article for the fix {fix}"


def solved_has_an_article(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    solved = {outcome.ticket for outcome in scenario.outcome if outcome.result == "solved"}
    for item in scenario.investigation:
        if item.ticket in solved and not _supported(item, data):
            yield f"{item.ticket}: solved without an article"


def _investigated(scenario: Scenario) -> Iterator[tuple[Ticket, Investigation]]:
    by_ticket = {item.ticket: item for item in scenario.investigation}
    yield from ((t, by_ticket[t.key]) for t in scenario.tickets if t.key in by_ticket)


def files_need_their_tool(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for ticket, item in _investigated(scenario):
        files = any(message.attachments for message in scenario.customer_messages(ticket))
        if files != ("open_ticket_file:content" in item.tools):
            yield f"{ticket.key}: open_ticket_file:content goes with an attachment"


def long_threads_need_their_tool(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for ticket, item in _investigated(scenario):
        if (len(ticket.thread) >= LONG_THREAD) != ("read_ticket:history" in item.tools):
            yield f"{ticket.key}: read_ticket:history goes with a long thread"


RULES = (
    ticket_keys_are_unique,
    named_tickets_exist,
    one_outcome_per_ticket,
    one_investigation_per_ticket,
    details_exist,
    fixes_exist,
    merges_name_a_ticket,
    new_recipients_are_named,
    articles_are_current,
    fixes_have_an_article,
    solved_has_an_article,
    files_need_their_tool,
    long_threads_need_their_tool,
)
