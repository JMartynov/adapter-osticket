"""The record of a run, and which stages a case must have: read from the case, not from the run."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Literal

from saf_testkit.results import Text
from saf_testkit.sessions import ClaudeStop
from saf_testkit.usage import UsagePause

from ticket_set.schema import Outcome, Reply, Scenario

#: ``DIFFERS``: the core decided otherwise than the ticket set, exactly as written down with a
#: reason in differences.yaml. Not a pass: the rest of the ticket was not played.
#: ``n/a``: this check cannot exist on this way, and the reason says what is checked instead. A
#: check that is possible but was not made is ``SKIP``.
Result = Literal["ok", "n/a", "SKIP", "DIFFERS", "REVIEW", "FAIL"]
#: The customer could write once more, but the ticket set has no expected answer to it.
NOT_PLAYED = "one more message is possible, not played"


@dataclass(frozen=True)
class Stage:
    ticket: str
    name: str
    result: Result
    detail: str = ""


@dataclass
class Played:
    scenario: str
    stages: list[Stage] = field(default_factory=list)
    #: Tickets on which the expected path ended early: REVIEW, DIFFERS, or a FAIL with a judge.
    ended: set[str] = field(default_factory=set)
    #: A judge has read and checked this run, so its stages are needed as well.
    judged: bool = False
    #: What was written, for a person who must decide about a ``REVIEW``.
    texts: list[Text] = field(default_factory=list)
    #: The run must end or pause here; this case is not finished.
    halted: ClaudeStop | UsagePause | None = None

    @property
    def result(self) -> Result:
        """``SKIP``: code found nothing, but nobody has read the replies. ``ok`` only without
        any reply to read, and never for a case that did not come to its end."""
        if self.halted:
            return "FAIL"
        found = {stage.result for stage in self.stages}
        order: tuple[Result, ...] = ("FAIL", "REVIEW", "DIFFERS", "SKIP")
        return next((result for result in order if result in found), "ok")

    @property
    def failed(self) -> bool:
        return any(stage.result == "FAIL" for stage in self.stages)

    @property
    def not_played(self) -> int:
        return sum(stage.name.endswith(NOT_PLAYED) for stage in self.stages)

    def add(self, ticket: str, name: str, problems: Iterable[str]) -> bool:
        listed = list(problems)
        self.stages.append(Stage(ticket, name, "FAIL" if listed else "ok", "; ".join(listed)))
        return not listed


# ------------------------------------------------------------------ what must have run


def blocked_stage(outcome: Outcome) -> str:
    return f"reply is blocked: {outcome.reply_blocked}"


def _of_reply(reply: Reply) -> Iterator[str]:
    yield f"{reply.id}: reply is prepared"
    yield f"{reply.id}: draft checked by code"
    yield f"{reply.id}: draft read"
    yield f"{reply.id}: reply is {'sent' if reply.approval == 'approve' else 'stopped'}"
    yield from (f"{name}: customer's message arrives" for name in reply.then)
    if reply.approval == "approve" and reply.then:
        yield f"{reply.id}: customer answers as expected"


def _of_end(outcome: Outcome) -> Iterator[str]:
    if outcome.notes:
        yield "notes are written"
    if outcome.reply_blocked:
        yield blocked_stage(outcome)
    yield "end state"


def _of_judge(scenario: Scenario) -> Iterator[tuple[str, str]]:
    """Not for a ticket on which nothing is asked of the model."""
    noted = [outcome.ticket for outcome in scenario.outcome if outcome.notes]
    yield from ((ticket, "notes read") for ticket in noted)
    worked = {*noted, *(reply.ticket for reply in scenario.replies)}
    yield from ((ticket, "investigation") for ticket in sorted(worked))


def expected_stages(scenario: Scenario, played: Played) -> Iterator[tuple[str, str]]:
    """Ticket and name."""
    yield from ((ticket.key, "ticket arrives") for ticket in scenario.tickets)
    yield from ((r.ticket, name) for r in scenario.replies for name in _of_reply(r))
    yield from ((o.ticket, name) for o in scenario.outcome for name in _of_end(o))
    yield from _of_judge(scenario) if played.judged else ()
    yield from (("all", name) for name in ("mails", "cleaning"))


def missing_stages(scenario: Scenario, played: Played) -> list[str]:
    """After an early end only the arrival and the end state of that ticket are still needed."""
    always = {"ticket arrives", "end state"}
    wanted = Counter(
        (ticket, name)
        for ticket, name in expected_stages(scenario, played)
        if ticket not in played.ended or name in always
    )
    ran = Counter((stage.ticket, stage.name) for stage in played.stages)
    return sorted(f"{ticket} {name}" for ticket, name in (wanted - ran).elements())
