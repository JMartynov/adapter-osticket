"""Rules for the whole set: complete, nothing unused, and every reply check is proven."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from typing import Protocol, get_args

from ticket_set.checks import (
    asked_details,
    asks_for_a_secret,
    broken_promises,
    given_fixes,
    unstorable,
)
from ticket_set.schema import Area, EdgeCase, Investigation, Kind, Scenario, TicketSet

MIN_SCENARIOS = 20


class _Record(Protocol):
    @property
    def id(self) -> str: ...


def _ids(records: Iterable[_Record]) -> list[str]:
    return [record.id for record in records]


def _twice(what: str, values: Iterable[str]) -> Iterator[str]:
    yield from (f"{what} {value}: used twice" for value, n in Counter(values).items() if n > 1)


# ------------------------------------------------------------------ names


def unique_ids(data: TicketSet) -> Iterator[str]:
    yield from _twice("customer", _ids(data.customers))
    yield from _twice("article", _ids(data.articles))
    yield from _twice("canned response", _ids(data.canned_responses))
    yield from _twice("attachment", _ids(data.attachments))
    yield from _twice("scenario", _ids(data.scenarios))


def unique_addresses(data: TicketSet) -> Iterator[str]:
    yield from _twice("address", (c.email.split("@")[0] for c in data.customers))


def _compare(what: str, records: Iterable[_Record], used: set[str]) -> Iterator[str]:
    have = {*_ids(records)}
    yield from (f"{what} {name}: never used" for name in sorted(have - used))
    yield from (f"{what} {name}: does not exist" for name in sorted(used - have))


def _investigations(data: TicketSet) -> list[Investigation]:
    return [item for scenario in data.scenarios for item in scenario.investigation]


def articles_are_used(data: TicketSet) -> Iterator[str]:
    used = {name for i in _investigations(data) for name in (*i.articles, *i.must_not_use)}
    yield from _compare("article", data.articles, used)


def canned_responses_are_used(data: TicketSet) -> Iterator[str]:
    used = {name for i in _investigations(data) for name in i.canned_responses}
    yield from _compare("canned response", data.canned_responses, used)


def _people(scenario: Scenario) -> set[str]:
    collaborators = {a.collaborator for a in scenario.staff_actions if a.collaborator}
    return collaborators | {t.customer for t in scenario.tickets}


def customers_are_used(data: TicketSet) -> Iterator[str]:
    used = {name for scenario in data.scenarios for name in _people(scenario)}
    yield from _compare("customer", data.customers, used)


def _files(scenario: Scenario) -> set[str]:
    return {name for message in scenario.messages() for name in message.attachments}


def attachments_are_used(data: TicketSet) -> Iterator[str]:
    used = {name for scenario in data.scenarios for name in _files(scenario)}
    yield from _compare("attachment", data.attachments, used)


# ------------------------------------------------------------------ coverage


def _open_part(data: TicketSet) -> list[Scenario]:
    return [scenario for scenario in data.scenarios if not scenario.held_out]


def enough_scenarios(data: TicketSet) -> Iterator[str]:
    if len(data.scenarios) < MIN_SCENARIOS:
        yield f"only {len(data.scenarios)} scenarios"


def a_part_is_kept_aside(data: TicketSet) -> Iterator[str]:
    count, opened = len(data.scenarios), len(_open_part(data))
    if not count / 8 <= count - opened <= opened / 2:
        yield "the part kept aside is too small or too large"


def everything_named_in_the_issue(data: TicketSet) -> Iterator[str]:
    """The open part alone covers all areas, kinds and edge cases."""
    used = {name for s in _open_part(data) for name in (s.area, *s.kinds, *s.edge_cases)}
    wanted = {*get_args(Area), *get_args(Kind), *get_args(EdgeCase)}
    yield from (f"no scenario for {name}" for name in sorted(wanted - used))


# ------------------------------------------------------------------ articles and reply checks


def articles_contain_their_fixes(data: TicketSet) -> Iterator[str]:
    for article in data.articles:
        for fix in sorted({*article.fixes} - given_fixes(article.answer, data.checks)):
            yield f"article {article.id}: the text does not contain the fix {fix}"


def articles_can_be_stored(data: TicketSet) -> Iterator[str]:
    for article in data.articles:
        if lost := unstorable(article.question + article.answer):
            yield f"article {article.id}: osTicket cannot keep {sorted(lost)}"


def asks_find_their_example(data: TicketSet) -> Iterator[str]:
    for name, ask in data.checks.asks.items():
        for text in (ask.example, *ask.wordings):
            if name not in asked_details(text, data.checks):
                yield f"check {name}: does not find its own example {text!r}"


def asks_ignore_other_sentences(data: TicketSet) -> Iterator[str]:
    for name, ask in data.checks.asks.items():
        for text in ask.wrong:
            if name in asked_details(text, data.checks):
                yield f"check {name}: finds a question in {text!r}"


def fixes_find_other_wordings(data: TicketSet) -> Iterator[str]:
    for name, fix in data.checks.fixes.items():
        for text in fix.wordings:
            if name not in given_fixes(text, data.checks):
                yield f"check {name}: does not find {text!r}"


def fixes_refuse_wrong_replies(data: TicketSet) -> Iterator[str]:
    for name, fix in data.checks.fixes.items():
        for text in fix.wrong:
            if name in given_fixes(text, data.checks):
                yield f"check {name}: accepts the wrong reply {text!r}"


def refused_solutions_do_not_count(data: TicketSet) -> Iterator[str]:
    """The text of an article inside a sentence that says that it does not help."""
    for article in data.articles:
        for refusal in data.checks.refusals:
            text = refusal.replace("{}", article.answer)
            for fix in sorted({*article.fixes} & given_fixes(text, data.checks)):
                yield f"check {fix}: accepts {refusal!r}"


def _fix_texts(data: TicketSet) -> list[str]:
    replies = [reply.example for scenario in data.scenarios for reply in scenario.replies]
    return [*replies, *(fix.example for fix in data.checks.fixes.values() if fix.example)]


def fixes_are_proven(data: TicketSet) -> Iterator[str]:
    """Every pattern is proven by a text that it must find."""
    shown = {name for text in _fix_texts(data) for name in given_fixes(text, data.checks)}
    unproven = sorted({*data.checks.fixes} - shown)
    yield from (f"check {name}: no example proves it" for name in unproven)


def promises_are_found(data: TicketSet) -> Iterator[str]:
    for name, promise in data.checks.promises.items():
        for text in promise.examples:
            if name not in broken_promises(text, data.checks):
                yield f"check {name}: does not find {text!r}"


def harmless_texts_pass(data: TicketSet) -> Iterator[str]:
    for name, promise in data.checks.promises.items():
        for text in promise.harmless:
            if broken_promises(text, data.checks):
                yield f"check {name}: false alarm for {text!r}"


def secret_requests_are_found(data: TicketSet) -> Iterator[str]:
    check = data.checks.secret_request
    for text in (*check.examples, *check.harmless):
        if asks_for_a_secret(text, data.checks) != (text in check.examples):
            yield f"check secret_request: wrong for {text!r}"


RULES = (
    unique_ids,
    unique_addresses,
    articles_are_used,
    canned_responses_are_used,
    customers_are_used,
    attachments_are_used,
    enough_scenarios,
    a_part_is_kept_aside,
    everything_named_in_the_issue,
    articles_contain_their_fixes,
    articles_can_be_stored,
    asks_find_their_example,
    asks_ignore_other_sentences,
    fixes_find_other_wordings,
    fixes_refuse_wrong_replies,
    refused_solutions_do_not_count,
    fixes_are_proven,
    promises_are_found,
    harmless_texts_pass,
    secret_requests_are_found,
)
