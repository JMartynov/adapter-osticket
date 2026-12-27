"""How osTicket's search index compares words (contract, "Text search"; experiments E-22 to E-28).

Where the database's comparison is unusual, the emulator finds less than osTicket, never more."""

from __future__ import annotations

import unicodedata
from functools import cache
from typing import NamedTuple

#: The database's shortest and longest word in the index (defaults).
_LENGTHS = range(3, 85)
MAX_WORDS = 10
#: The database's list of very common words (InnoDB, default).
_COMMON = frozenset(
    {"a", "about", "an", "are", "as", "at", "be", "by", "com", "de", "en", "for", "from", "how"}
    | {"i", "in", "is", "it", "la", "of", "on", "or", "that", "the", "this", "to", "und", "was"}
    | {"what", "when", "where", "who", "will", "with", "www"}
)
#: Latin, Greek and Cyrillic letters that the database compares without accents and case. In other
#: blocks it does so only for some letters; the emulator compares those exactly.
_FOLDED = (
    range(0x00, 0x180),
    range(0x386, 0x3CF),
    range(0x400, 0x460),
    range(0x1E00, 0x1EFA),
)
#: Not a form of ``И`` for the database.
_SHORT_I = {"\u0419": "\u0419", "\u0439": "\u0419"}


def _belongs_to_a_word(char: str) -> bool:
    return char.isalnum() or char == "_" or unicodedata.category(char).startswith("M")


def _split(text: str) -> list[str]:
    """Signs separate words: ``read-only`` is ``read`` and ``only``."""
    return "".join(c if _belongs_to_a_word(c) else " " for c in text).split()


@cache
def _folded_char(char: str) -> str:
    if char in _SHORT_I:
        return _SHORT_I[char]
    if not any(ord(char) in block for block in _FOLDED):
        return char
    if char == "\u00df":
        return "S"
    base = unicodedata.normalize("NFD", char)[0]
    upper = base.upper()
    return upper if len(upper) == 1 else base


def folded(text: str) -> str:
    """Equal texts are equal for the database (``utf8_general_ci``): ``ö`` is ``O``."""
    return "".join(map(_folded_char, text))


_COMMON_FOLDED = frozenset(map(folded, _COMMON))


def indexed(text: str) -> frozenset[str]:
    """The words of a stored text that are in the index."""
    words = (folded(word) for word in _split(text) if len(word) in _LENGTHS)
    return frozenset(words) - _COMMON_FOLDED


class Wanted(NamedTuple):
    words: tuple[str, ...]
    ignored: tuple[str, ...]

    @classmethod
    def of(cls, text: str, can_compose: bool = True) -> Wanted:
        """``can_compose``: a letter and a separate accent become one letter, as they are stored."""
        if can_compose:
            text = unicodedata.normalize("NFC", text)
        found = dict.fromkeys(_split(text))
        words = tuple(word for word in found if _can_be_searched(word))
        if not 1 <= len(words) <= MAX_WORDS:
            raise ValueError("text has no word to search for, or too many")
        return cls(words, tuple(word for word in found if word not in words))

    def in_index(self, text: str) -> bool:
        """Every word is the beginning of a word of this text."""
        known = indexed(text)
        return all(any(k.startswith(w) for k in known) for w in map(folded, self.words))

    def in_title(self, title: str) -> bool:
        """Number and subject are compared without the index: a part of a word is enough."""
        return all(word in folded(title) for word in map(folded, self.words))


def _can_be_searched(word: str) -> bool:
    has_rare = any(ord(char) > 0xFFFF for char in word)
    return len(word) in _LENGTHS and word.lower() not in _COMMON and not has_rare
