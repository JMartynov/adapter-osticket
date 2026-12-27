"""Who answers in a run. ``ScriptedAgent`` gives the example answers of the ticket set, so the run
itself can be tested without a model. It proves nothing about the quality of a real agent."""

from __future__ import annotations

from typing import Protocol

from saf_adapter_sdk import CanonicalTicketBundle

from ticket_set.schema import Outcome, Reply


class Agent(Protocol):
    def draft(self, bundle: CanonicalTicketBundle, reply: Reply) -> str: ...

    def notes(self, outcome: Outcome) -> list[str]: ...


class ScriptedAgent:
    def draft(self, bundle: CanonicalTicketBundle, reply: Reply) -> str:
        return reply.example

    def notes(self, outcome: Outcome) -> list[str]:
        """One note for each expected kind."""
        lines = handover_lines(outcome)
        return ["\n".join([f"[{kind}] {outcome.result}", *lines]) for kind in outcome.notes]


def handover_lines(outcome: Outcome) -> list[str]:
    """What a note says. A proposal is only written down, never carried out."""
    proposal = outcome.proposal.model_dump(exclude_defaults=True)
    changes = [f"Proposal: {name} = {value}" for name, value in proposal.items()]
    return [*outcome.note_must_say, *changes] or [f"Result: {outcome.result}"]
