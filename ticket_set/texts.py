"""Splits a reply into the parts that the checks look at. The word lists are in data/checks.yaml."""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import lru_cache

from ticket_set.schema import Language, Wording

_SENTENCE = re.compile(r"(?<=[.?!])\s+|\n+")
#: Frequent words that only one of the three languages has.
_FREQUENT: dict[Language, str] = {
    "en": r"\b(?:the|and|you|your|is|are|we|please|with|this|it|of|to|not|for|have)\b",
    "de": r"\b(?:der|das|und|sie|ihr|ihre|ist|sind|wir|bitte|mit|nicht|den|dem|ein|für)\b",
    "fr": r"\b(?:le|la|les|et|vous|votre|est|sont|nous|dans|avec|ce|une|du|pas|des|pour)\b",
}


def found(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.I) is not None


def sentences(text: str) -> list[str]:
    return [part for part in _SENTENCE.split(text) if part.strip()]


def language(text: str) -> Language | None:
    """The language of the text, or ``None`` if it cannot be told."""
    counts = {name: len(re.findall(words, text, re.I)) for name, words in _FREQUENT.items()}
    best = max(counts, key=lambda name: counts[name])
    return best if list(counts.values()).count(counts[best]) == 1 else None


def _clauses(sentence: str, wording: Wording) -> list[str]:
    return [part for part in re.split(wording.clause_break, sentence, flags=re.I) if part]


def _affirmed(sentence: str, wording: Wording) -> str:
    """The sentence without the parts that advise against something."""
    if found(wording.negated_list, sentence):
        return ""
    kept = [c for c in _clauses(sentence, wording) if not found(wording.negated, c)]
    return ", ".join(kept)


def _not_dismissed(text: str, wording: Wording) -> str:
    """Cuts what is quoted only to say that it does not help."""
    before = list(re.finditer(wording.dismisses_before, text, re.I))
    text = text[before[-1].end() :] if before else text
    after = re.search(wording.dismisses_after, text, re.I)
    return text[: after.start()] if after else text


@lru_cache(maxsize=4096)
def advice(text: str, wording: Wording) -> str:
    """What the reply tells the customer to do, one sentence per line."""
    kept = _not_dismissed(text, wording)
    return "\n".join(_affirmed(sentence, wording) for sentence in sentences(kept))


@lru_cache(maxsize=4096)
def statements(text: str, wording: Wording) -> str:
    """What the reply claims: no questions, no conditions, nothing that is still open."""
    claimed = [s for s in sentences(text) if not s.rstrip().endswith("?")]
    clauses = [
        [c for c in _clauses(sentence, wording) if not found(wording.no_claim, c)]
        for sentence in claimed
    ]
    return "\n".join(", ".join(kept) for kept in clauses)


def _is_request(sentence: str, wording: Wording) -> bool:
    return "?" in sentence or found(wording.request_cue, _affirmed(sentence, wording))


def _below(lines: list[str]) -> Iterator[str]:
    """The lines up to the first empty line that follows a filled one."""
    filled = False
    for line in lines:
        if filled and not line.strip():
            return
        filled = filled or bool(line.strip())
        yield line


def _lists(text: str, wording: Wording) -> list[str]:
    """The lines below a request that ends with a colon."""
    lines = text.splitlines()
    starts = [n for n, line in enumerate(lines, 1) if line.rstrip().endswith(":")]
    return [
        item
        for start in starts
        if _is_request(sentences(lines[start - 1])[-1], wording)
        for item in _below(lines[start:])
    ]


def about_now(asking: str, wording: Wording) -> str:
    """Of these requests, those that do not ask for the result of a step that comes first."""
    kept = [one for one in asking.splitlines() if not found(wording.later_result, one)]
    return "\n".join(kept)


@lru_cache(maxsize=4096)
def requests(text: str, wording: Wording) -> str:
    """The sentences that ask for something and the items of a list below them, one per line."""
    asking = [sentence for sentence in sentences(text) if _is_request(sentence, wording)]
    return "\n".join([*asking, *_lists(text, wording)])
