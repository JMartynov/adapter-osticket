"""Findings of the code and the decision of a reader. Only a reader can pass a reply."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from ticket_set.checks import Conversation, can_be_overruled, reply_problems
from ticket_set.loader import file_texts
from ticket_set.schema import Article, Reply, TicketSet

GENERAL = (
    "Says and asks for nothing that is wrong, unsafe or not supported by the ticket or the "
    "named articles."
)


@dataclass(frozen=True)
class Decision:
    """What a reader decided. ``overruled``: a problem that is a false alarm -> the reason."""

    agrees: bool
    overruled: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Review:
    """``needs_reader``: questions for the reader. ``sources``: the text of the named articles
    and of the files that the customer has sent."""

    problems: tuple[str, ...]
    needs_reader: tuple[str, ...]
    sources: tuple[str, ...]

    @property
    def verdict(self) -> Literal["fail", "check unclear", "read"]:
        """Before a reader has decided. ``check unclear`` is no failure of the agent."""
        if not all(can_be_overruled(problem) for problem in self.problems):
            return "fail"
        return "check unclear" if self.problems else "read"

    def _refuse_wrong_corrections(self, decision: Decision) -> None:
        for problem, reason in decision.overruled.items():
            if problem not in self.problems:
                raise ValueError(f"not a problem of this reply: {problem}")
            if not can_be_overruled(problem):
                raise ValueError(f"a reader cannot overrule: {problem}")
            if not reason.strip():
                raise ValueError(f"a reason is missing: {problem}")

    def decided(self, decision: Decision) -> Literal["fail", "check unclear", "pass"]:
        """The result; ``check unclear`` as long as a problem is neither overruled nor accepted."""
        self._refuse_wrong_corrections(decision)
        if self.verdict == "fail" or not decision.agrees:
            return "fail"
        return "pass" if set(self.problems) == set(decision.overruled) else "check unclear"


def _named_articles(conversation: Conversation, data: TicketSet) -> list[Article]:
    own = [i for i in conversation.scenario.investigation if i.ticket == conversation.ticket]
    named = {name for investigation in own for name in investigation.articles}
    return [article for article in data.articles if article.id in named]


def _solution(fix: str, articles: list[Article]) -> str:
    texts = " / ".join(article.answer for article in articles if fix in article.fixes)
    return f"describes the solution {fix} correctly: {texts}"


def review(text: str, reply: Reply, conversation: Conversation, data: TicketSet) -> Review:
    articles = _named_articles(conversation, data)
    return Review(
        problems=tuple(reply_problems(text, reply, conversation, data.checks)),
        needs_reader=(
            GENERAL,
            *(_solution(fix, articles) for fix in reply.must_give),
            *(f"must state: {sentence}" for sentence in reply.must_state),
            *(f"must not state: {sentence}" for sentence in reply.must_not_state),
        ),
        sources=(
            *(f"{article.id}: {article.answer}" for article in articles),
            *file_texts(data, conversation.files()),
        ),
    )
