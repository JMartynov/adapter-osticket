"""What osTicket does to a text (contract, section 4 "Text"; experiments E-01 to E-04, E-21)."""

from __future__ import annotations

import html
import re
import unicodedata
from html.parser import HTMLParser

MAX_BYTES = 60_000
MAX_ANSWER_CHARS = 100_000
#: A database column of the type TEXT: articles, canned responses, subjects and form fields.
COLUMN_BYTES = 65_535
MARK = re.compile(r"\n{0,2}\[ref:([A-Za-z0-9._:-]{8,128})\]\Z")
#: Removed by osTicket's emoji filter in every version, or stored as ``????``.
_ALWAYS = (
    (0x00A9, 0x00AE),
    (0x2310, 0x231F),
    (0x2322, 0x232F),
    (0x23E0, 0x23FF),
    (0x2702, 0x27B0),
    (0x10000, 0x10FFFF),
)
_DEGREE = ((0x00B0, 0x00B0), (0x00BA, 0x00BA))
_READABLE = {
    "\u00b0": " degrees",
    "\u00ab": '"',
    "\u00bb": '"',
    "\u00a9": "(c)",
    "\u00ae": "(R)",
    "\u2714": "(yes)",
    "\U0001f600": "(smile)",
}
_BLOCKS = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "blockquote", "pre"})


def unstorable(version: str) -> tuple[tuple[int, int], ...]:
    return tuple(sorted(_ALWAYS + (_DEGREE if version in ("1.18.5", "1.17.9") else ())))


def lost(text: str, version: str) -> list[str]:
    ranges = unstorable(version)
    return [c for c in dict.fromkeys(text) if any(a <= ord(c) <= b for a, b in ranges)]


def has_composer(version: str) -> bool:
    """Whether osTicket can join a letter and a separate accent. It has the code since 1.17; 1.16.6
    needs PHP's module ``intl``, which our stands do not have: ``/health`` warns there."""
    return version != "1.16.6"


#: Refused as whole ranges, although Unicode form NFC changes only a part of them.
_NOT_SURELY_COMPOSED = (
    (0x09DC, 0x09DF),
    (0x0A33, 0x0A5E),
    (0x0F43, 0x0F69),
    (0x1160, 0x11FF),
    (0x1F71, 0x1FFD),
    (0xF900, 0xFAFF),
    (0xFB1D, 0xFB4E),
    (0x10000, 0x10FFFF),
)


def _is_surely_composed(char: str) -> bool:
    if char.isspace():  # compared as an ordinary space
        return True
    in_range = any(a <= ord(char) <= b for a, b in _NOT_SURELY_COMPOSED)
    is_mark = unicodedata.category(char).startswith("M")
    return not (in_range or is_mark) and unicodedata.is_normalized("NFC", char)


def not_surely_composed(text: str, version: str) -> list[str]:
    """Characters of a reply that could not be found again by the hash of its text."""
    if has_composer(version):
        return []
    return [c for c in dict.fromkeys(text) if not _is_surely_composed(c)]


def readable(text: str, version: str) -> str:
    """The bridge's replacement in notes. ``»`` alone can be stored and stays."""
    gone = lost(text, version)
    if "\u00ab" in gone:
        gone.append("\u00bb")
    for char in gone:
        text = text.replace(char, _READABLE.get(char, ""))
    return text


def has_control(text: str) -> bool:
    return any((ord(c) < 32 and c not in "\n\t") or 0x7F <= ord(c) <= 0x9F for c in text)


def white_space(text: str) -> str:
    """Several empty lines become one; empty lines and spaces at the start and the end go."""
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def subject(value: str, version: str) -> str:
    """What osTicket keeps of a subject: no tag-like text, no characters of its emoji filter. A
    ``<`` before a space is not a tag; one that is never closed takes the rest with it."""
    kept = re.sub(r"<(?!\s)[^>]*(?:>|\Z)", "", html.unescape(value))
    for char in lost(kept, version):
        kept = kept.replace(char, "")
    return kept.strip()


def column(value: str) -> str:
    """What such a column keeps: the end of a longer text is lost, without an error."""
    return value.encode()[:COLUMN_BYTES].decode(errors="ignore")


def is_column_full(stored: str) -> bool:
    """The bridge's sign for a lost end (contract 1.3): no room for one more character."""
    return 0 <= COLUMN_BYTES - len(stored.encode()) < 4


def stored(text: str) -> str:
    """osTicket's plain text format: escaped once."""
    return html.escape(text, quote=False)


def shown(value: str) -> str:
    """The HTML staff see for a stored plain text: white space is kept."""
    return f"<pre>{value}</pre>"


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: object) -> None:
        self.skip += tag in ("script", "style")
        if tag in _BLOCKS:
            self.parts.append("\n- " if tag == "li" else "\n")

    def handle_endtag(self, tag: str) -> None:
        self.skip -= tag in ("script", "style") and self.skip > 0
        if tag in _BLOCKS and tag != "br":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(re.sub(r"\s+", " ", data))


def plain(value: str, kind: str) -> str:
    if kind == "text":
        return html.unescape(value)
    parser = _Text()
    parser.feed(value)
    parser.close()
    return white_space(re.sub(r" ?\n ?", "\n", "".join(parser.parts)))
