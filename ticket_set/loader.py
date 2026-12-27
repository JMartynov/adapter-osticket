"""Reads the ticket set. ``load`` checks the schema, ``validate.problems`` the content."""

from __future__ import annotations

import re
from collections.abc import Collection
from pathlib import Path
from typing import Any

import yaml

from ticket_set.schema import Attachment, TicketSet

DATA = Path(__file__).resolve().parent / "data"
HELD_OUT = "held_out.yaml"
#: osTicket gives the visible number when the ticket is created, so texts only refer to it.
NUMBER = re.compile(r"\{\{ticket_number:(t\d)\}\}")


#: The C version is ten times faster, but not every installation has it.
_YAML = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def read_raw(data: Path = DATA) -> dict[str, Any]:
    """All files as plain data, before the schema check."""

    def read(path: Path) -> Any:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=_YAML)  # noqa: S506

    raw: dict[str, Any] = {
        name: read(data / f"{name}.yaml")
        for name in ("customers", "articles", "canned_responses", "attachments", "checks")
    }
    raw["scenarios"] = [
        {**scenario, "held_out": path.name == HELD_OUT}
        for path in sorted((data / "scenarios").glob("*.yaml"))
        for scenario in read(path)
    ]
    return raw


def load(data: Path = DATA) -> TicketSet:
    return TicketSet.model_validate(read_raw(data))


def content_of(attachment: Attachment) -> str:
    return (DATA / "attachments" / attachment.file).read_text(encoding="utf-8")


def file_texts(data: TicketSet, names: Collection[str]) -> list[str]:
    """For a reader, who cannot check without them what a file shows."""
    return [f"file {a.shown_as}: {content_of(a)}" for a in data.attachments if a.id in names]


def with_numbers(text: str, numbers: dict[str, str]) -> str:
    """Puts the real ticket numbers into a text, for example ``{"t2": "482913"}``."""
    return NUMBER.sub(lambda match: numbers[match.group(1)], text)
