"""The table of scenarios in docs/ticket-set.md; a test compares both."""

from __future__ import annotations

from typing import get_args

from ticket_set.schema import Area, Scenario, TicketSet

HEAD = "| No. | Scenario | What happens | Kinds and edge cases | End state (replies) | Kept aside |"


def _words(names: list[str]) -> str:
    return ", ".join(name.replace("_", " ") for name in names)


def _row(number: int, scenario: Scenario) -> str:
    cells = (
        str(number),
        f"`{scenario.id}`",
        scenario.title,
        _words([*scenario.kinds, *scenario.edge_cases]),
        "; ".join(f"{_words([o.result])} ({o.replies})" for o in scenario.outcome),
        "yes" if scenario.held_out else "",
    )
    return f"| {' | '.join(cells)} |".replace("  ", " ")


def table(data: TicketSet) -> str:
    """In the order of the areas; the part kept aside comes last."""
    areas = get_args(Area)
    ordered = sorted(data.scenarios, key=lambda s: (s.held_out, areas.index(s.area)))
    lines = [HEAD, "| --- | --- | --- | --- | --- | --- |"]
    return "\n".join([*lines, *(_row(n, s) for n, s in enumerate(ordered, 1))])
