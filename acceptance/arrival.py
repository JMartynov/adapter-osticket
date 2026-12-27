"""What the agent sees of the messages, compared with the ticket set itself: text and files."""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass

from saf_adapter_sdk import unstorable_in

from acceptance.stand import BaseStand
from ticket_set.loader import content_of, with_numbers
from ticket_set.schema import Message, Ticket

#: Name and content, in order.
Files = tuple[tuple[str, bytes], ...]
_TAG = re.compile(r"<[^>]*>")


@dataclass(frozen=True)
class Seen:
    text: str
    auto_reply: bool
    files: Files


def thread_of(ticket: Ticket) -> list[Message]:
    return [ticket, *sorted(ticket.thread, key=lambda entry: entry.at_min)]


async def _content(stand: BaseStand, attachment: str) -> bytes:
    stream = await stand.agent().download_attachment_stream(attachment)
    return b"" if stream is None else b"".join([part async for part in stream])


async def seen(stand: BaseStand, key: str) -> tuple[list[Seen], int]:
    """The messages through the connector, oldest first, and how many older ones it left out."""
    bundle = await stand.agent().get_ticket_bundle(stand.ids[key])
    names = {a.attachment_id: a.filename for a in bundle.attachments}
    messages = []
    for entry in bundle.entries:
        files = [(names.get(i, ""), await _content(stand, i)) for i in entry.attachment_ids]
        messages.append(Seen(entry.body, entry.is_auto_reply is True, tuple(files)))
    return messages, bundle.older_entries_omitted


def _after(text: str, at: set[int], sign: str) -> set[int]:
    """The places in ``text`` where it can go on after ``sign``, from any of the places ``at``."""
    return {place + len(sign) for place in at if text.startswith(sign, place)}


def _arrived(wanted: str, text: str, lost: set[str]) -> bool:
    """osTicket removes emoji and some signs; others the database stores as ???? (𝒦, on 1.18.5).
    A space may come or go only next to such a character."""
    at = {0}
    for number, sign in enumerate(wanted):
        after = _after(text, at, sign)
        if sign in lost:
            after |= at | _after(text, at, "????")
            after |= _after(text, after, " ")
        elif sign == " " and lost & set(wanted[max(number - 1, 0) : number + 2]):
            after |= at
        at = after
    return len(text) in at


def _same_text(message: Message, stand: BaseStand, text: str) -> bool:
    """HTML reaches the agent as plain text: the same words in the same order. What the helpdesk
    is known to lose may be missing, and nothing else."""
    body = with_numbers(message.body, stand.numbers)
    if message.format == "html":
        body = html.unescape(_TAG.sub(" ", body))
    lost = set(unstorable_in(body, stand.lost_characters))
    if not lost:
        return body.split() == text.split()
    return _arrived(" ".join(body.split()), " ".join(text.split()), lost)


def _attached(message: Message, stand: BaseStand) -> Files:
    known = {a.id: a for a in stand.data.attachments}
    files = [known[name] for name in message.attachments]
    return tuple((a.shown_as, content_of(a).encode()) for a in files)


def _names(files: Files) -> list[str]:
    return [name for name, _ in files]


def _file_problems(message: Message, found: Seen, stand: BaseStand) -> list[str]:
    wanted = _attached(message, stand)
    if _names(found.files) != _names(wanted):
        return [f"{len(found.files)} files or other names, expected {len(wanted)}"]
    return [] if found.files == wanted else ["a file has another content"]


def differences(message: Message, found: Seen, stand: BaseStand) -> list[str]:
    text = [] if _same_text(message, stand, found.text) else ["another text"]
    return text + _file_problems(message, found, stand)


def thread_problems(
    wanted: Sequence[Message], found: Sequence[Seen], omitted: int, stand: BaseStand
) -> list[str]:
    """A long thread is cut at its old end, and the connector must say so."""
    if not found or len(found) + omitted != len(wanted):
        return [f"{len(found)} messages and {omitted} left out, expected {len(wanted)}"]
    pairs = zip(wanted[omitted:], found, strict=True)
    return [
        f"message {number}: {problem}"
        for number, (message, one) in enumerate(pairs, start=omitted + 1)
        for problem in differences(message, one, stand)
    ]
