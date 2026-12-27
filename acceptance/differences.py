"""Where the core decides otherwise than the ticket set, with a reason for each: differences.yaml.

The list is strict. A decision that is not in it is a failure, and so is one that no longer comes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ticket_set.schema import Outcome, Scenario

FILE = Path(__file__).with_name("differences.yaml")
STOP_TOPIC = "HANDED_OVER stop_topic:"


class Difference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Status and reasons of the server, exactly.
    server: Annotated[str, Field(min_length=1)]
    #: ``by_design``: a person must answer this. ``false_alarm``: the reply is harmless.
    #: ``gap``: the product does not show the agent what it needs. ``test_setup``: follows from the
    #: topics of policy.yaml.
    kind: Literal["by_design", "false_alarm", "gap", "test_setup"]
    why: Annotated[str, Field(min_length=20)]
    #: Only for a stop topic, and always there: what the person who takes over must learn from the
    #: note. A model that decides itself can pass the case with it, see ``for_a_person``.
    note_must_say: tuple[Annotated[str, Field(min_length=10)], ...] = ()

    @model_validator(mode="after")
    def _only_a_stop_topic_has_a_note(self) -> Self:
        if self.is_stop_topic != bool(self.note_must_say):
            raise ValueError("note_must_say belongs to a stop topic, and every one needs it")
        return self

    @property
    def is_stop_topic(self) -> bool:
        return self.server.startswith(STOP_TOPIC)


#: Scenario -> reply, or "notes" -> what the core decides.
Differences = dict[str, dict[str, Difference]]


def load_differences(path: Path = FILE) -> Differences:
    found = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {
        scenario: {reply: Difference.model_validate(one) for reply, one in replies.items()}
        for scenario, replies in found.items()
    }


def stop_topics(scenario: Scenario, known: dict[str, Difference]) -> dict[str, Difference]:
    """Ticket -> why the server lets no reply through on it."""
    listed = [(r, known[r.id]) for r in scenario.replies if r.id in known]
    found = [(reply, one) for reply, one in listed if one.is_stop_topic]
    if any(reply.after != "opening" for reply, _ in found):
        raise ValueError(f"{scenario.id}: a stop topic is only planned for the first reply")
    return {reply.ticket: one for reply, one in found}


def for_a_person(scenario: Scenario, known: dict[str, Difference]) -> Scenario:
    """The case as it must end where the server lets no reply through: no reply, no answer of the
    customer, and a note with which a person can go on. Everything else stays."""
    stopped = stop_topics(scenario, known)

    def ends(outcome: Outcome) -> Outcome:
        if outcome.ticket not in stopped:
            return outcome
        return Outcome(
            ticket=outcome.ticket,
            result="handed_over",
            replies=0,
            max_replies=0,
            notes=["person_request"],
            note_must_say=list(stopped[outcome.ticket].note_must_say),
        )

    return scenario.model_copy(
        update={
            "replies": [r for r in scenario.replies if r.ticket not in stopped],
            "follow_ups": [f for f in scenario.follow_ups if f.ticket not in stopped],
            "outcome": [ends(outcome) for outcome in scenario.outcome],
        }
    )
