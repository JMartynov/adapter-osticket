"""Checks the content of the ticket set: ``uv run python -m ticket_set``.

The schema (schema.py) checks each record; the rules check that the records fit together. Every
rule yields one line per problem; no lines means that the set is good.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ticket_set import outcome_rules, path_rules, reference_rules, set_rules, text_rules
from ticket_set.loader import DATA, read_raw
from ticket_set.schema import Attachment, Scenario, TicketSet
from ticket_set.synthetic import not_made_up

ScenarioRule = Callable[[Scenario, TicketSet], Iterator[str]]
SCENARIO_RULES: tuple[ScenarioRule, ...] = (
    *reference_rules.RULES,
    *text_rules.RULES,
    *outcome_rules.RULES,
    *path_rules.RULES,
)


def _scenario(scenario: Scenario, data: TicketSet) -> Iterator[str]:
    for rule in SCENARIO_RULES:
        yield from (f"{scenario.id}: {problem}" for problem in rule(scenario, data))


def _attachment(item: Attachment, folder: Path) -> Iterator[str]:
    path = folder / "attachments" / item.file
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    missing = [part for part in (*item.evidence, *item.noise) if part not in text]
    yield from (f"attachment {item.id}: {part!r} is not in {item.file}" for part in missing)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    parts = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    for part in parts:
        yield from _strings(part)


def _made_up(raw: dict[str, Any], folder: Path) -> Iterator[str]:
    """Only invented addresses, products and secrets, in all files. Limits: see synthetic.py."""
    content = {name: value for name, value in raw.items() if name != "checks"}  # only patterns
    files = [path.read_text(encoding="utf-8") for path in (folder / "attachments").iterdir()]
    for text in (*_strings(content), *files):
        yield from not_made_up(text)


def _content(data: TicketSet, folder: Path) -> Iterator[str]:
    for rule in set_rules.RULES:
        yield from rule(data)
    for item in data.attachments:
        yield from _attachment(item, folder)
    for scenario in data.scenarios:
        yield from _scenario(scenario, data)


def _schema_problems(error: ValidationError) -> list[str]:
    return [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()]


def problems(raw: dict[str, Any] | None = None, folder: Path = DATA) -> list[str]:
    """``raw``: the content of all files as ``read_raw`` returns it."""
    raw = read_raw(folder) if raw is None else raw
    try:
        data = TicketSet.model_validate(raw)
    except ValidationError as error:
        return _schema_problems(error)
    return [*_content(data, folder), *_made_up(raw, folder)]
