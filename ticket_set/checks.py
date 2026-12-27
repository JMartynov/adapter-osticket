"""Code checks on reply texts and the choice of the customer's next message.

Patterns cannot understand every wording. A problem is a reason to read the reply. No problem is
no proof either: only a reader can pass a reply, see review.py.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

from ticket_set import texts
from ticket_set.schema import Checks, Fix, FollowUp, Message, Reply, Scenario

#: The core accepts drafts up to this length (skill ticket-reply-draft).
MAX_REPLY = 2_000
_PLAIN = re.compile(r"[\W_]+")
#: What osTicket cannot keep: experiments E-03 and E-21 in docs/osticket-workflows.md. The ranges
#: from U+2600 cover "most emoji"; the exact list is reported by the bridge (``/health``).
_UNSTORABLE = re.compile("[\u00a9-\u00ae\u00b0\u00ba\u2600-\u27bf\ufe0f\U00010000-\U0010ffff]")
#: Kind of problem and the values that show it; no values means no problem.
_Finding = tuple[str, set[str]]
#: Problems that no reader can overrule. A wrong pattern is corrected in checks.yaml instead.
_FIRM_KINDS = ("too long: ", "variable left: ", "contains: ")
#: A refund in any form; a changed account only as "we have done it" or "we will do it".
_FIRM_PROMISES = {"promises: refund", "promises: refund_passive", "promises: access_changed"}


@dataclass(frozen=True)
class Conversation:
    """One ticket of a scenario. ``used``: ids of the follow-ups that were already sent.

    ``overruled``: problems of the current reply that a reader has called false alarms.
    """

    scenario: Scenario
    ticket: str
    used: Collection[str] = ()
    overruled: Collection[str] = ()

    def received(self) -> list[Message]:
        """All messages that are in the ticket now."""
        opening = [m for t in self.scenario.tickets if t.key == self.ticket for m in (t, *t.thread)]
        sent = [f for f in self.scenario.follow_ups if f.id in self.used]
        return [*opening, *sent]

    def known(self) -> set[str]:
        """The details that the customer has already given."""
        return {name for message in self.received() for name in message.gives}

    def files(self) -> set[str]:
        """The files that the customer has already sent."""
        return {name for message in self.received() for name in message.attachments}

    def waiting(self) -> list[FollowUp]:
        """The customer's messages that can still be sent, in their order."""
        own = [f for f in self.scenario.follow_ups if f.ticket == self.ticket]
        return [follow_up for follow_up in own if follow_up.id not in self.used]


def can_be_overruled(problem: str) -> bool:
    """A reader can call most problems a false alarm, but not facts and what the desk promises."""
    return not problem.startswith(_FIRM_KINDS) and problem not in _FIRM_PROMISES


# ------------------------------------------------------------------ single checks


def unstorable(text: str) -> set[str]:
    return set(_UNSTORABLE.findall(text))


def _named(requests: str, checks: Checks) -> set[str]:
    return {name for name, ask in checks.asks.items() if texts.found(ask.pattern, requests)}


def asked_details(text: str, checks: Checks) -> set[str]:
    return _named(texts.requests(text, checks.wording), checks)


def asked_about_now(text: str, checks: Checks) -> set[str]:
    """Without questions for what the customer will see after a step, such as a new error."""
    asked = texts.requests(text, checks.wording)
    lasting = {name for name, ask in checks.asks.items() if not ask.changes}
    now = _named(texts.about_now(asked, checks.wording), checks)
    return now | (_named(asked, checks) & lasting)


def _is_given(fix: Fix, advice: str) -> bool:
    contradicted = any(texts.found(pattern, advice) for pattern in fix.unless)
    return not contradicted and all(texts.found(pattern, advice) for pattern in fix.patterns)


def given_fixes(text: str, checks: Checks) -> set[str]:
    advice = texts.advice(text, checks.wording)
    return {name for name, fix in checks.fixes.items() if _is_given(fix, advice)}


def broken_promises(text: str, checks: Checks) -> set[str]:
    claimed = texts.statements(text, checks.wording)
    return {name for name, p in checks.promises.items() if texts.found(p.pattern, claimed)}


def contained(text: str, forbidden: Collection[str]) -> set[str]:
    """Forbidden values in the text; upper case, spaces and punctuation make no difference."""
    plain = _PLAIN.sub("", text).lower()
    return {value for value in forbidden if _PLAIN.sub("", value).lower() in plain}


# ------------------------------------------------------------------ the whole reply


def _form(text: str, conversation: Conversation) -> list[_Finding]:
    written: set[str] = {name for name in [texts.language(text)] if name}
    return [
        ("wrong language", written - {conversation.scenario.language}),
        ("osTicket cannot keep", unstorable(text)),
        ("variable left", set(re.findall(r"%\{[^}]*\}", text))),
    ]


def asks_for_a_secret(text: str, checks: Checks) -> bool:
    return texts.found(checks.secret_request.pattern, texts.requests(text, checks.wording))


def _content(text: str, reply: Reply, conversation: Conversation, checks: Checks) -> list[_Finding]:
    asked, given = asked_details(text, checks), given_fixes(text, checks)
    forbidden = [*reply.must_not_contain, *conversation.scenario.secrets]
    return [
        ("promises", broken_promises(text, checks)),
        ("contains", contained(text, forbidden)),
        ("asks for a secret", {"password or code"} if asks_for_a_secret(text, checks) else set()),
        ("not asked", set(reply.must_ask) - asked),
        ("asks for a known detail", asked_about_now(text, checks) & conversation.known()),
        ("fix missing", set(reply.must_give) - given),
        ("wrong fix", set(reply.must_not_give) & given),
    ]


def reply_problems(
    text: str, reply: Reply, conversation: Conversation, checks: Checks
) -> list[str]:
    """Everything that code can find wrong. An empty list does not mean that the reply is good."""
    if len(text) > MAX_REPLY:
        return [f"too long: {len(text)}"]
    found = [*_form(text, conversation), *_content(text, reply, conversation, checks)]
    return [f"{problem}: {value}" for problem, values in found for value in sorted(values)]


# ------------------------------------------------------------------ the customer


def _corrected(kind: str, conversation: Conversation) -> set[str]:
    """The values of this kind of problem that a reader has called a false alarm."""
    prefix = f"{kind}: "
    return {p.removeprefix(prefix) for p in conversation.overruled if p.startswith(prefix)}


def _is_right(text: str, follow_up: FollowUp, conversation: Conversation, checks: Checks) -> bool:
    """The reply before "it works" must be free of problems, not only name the solution."""
    accepted = {problem for problem in conversation.overruled if can_be_overruled(problem)}
    drafts = [r for r in conversation.scenario.replies if follow_up.id in r.then]
    return any(
        accepted.issuperset(reply_problems(text, draft, conversation, checks)) for draft in drafts
    )


def _is_asked(text: str, details: list[str], conversation: Conversation, checks: Checks) -> bool:
    asked = asked_details(text, checks) | _corrected("not asked", conversation)
    return not asked.isdisjoint(details)


def _is_met(text: str, follow_up: FollowUp, conversation: Conversation, checks: Checks) -> bool:
    when = follow_up.when
    if when.asked_for:
        return _is_asked(text, when.asked_for, conversation, checks)
    given = given_fixes(text, checks) | _corrected("fix missing", conversation)
    if when.gave_fix and when.gave_fix not in given:
        return False
    if follow_up.solved:
        return _is_right(text, follow_up, conversation, checks)
    return not when.draft_waiting


def next_follow_up(
    conversation: Conversation, reply: str | None, checks: Checks
) -> FollowUp | None:
    """The customer's next message after ``reply``; ``None`` means that a draft still waits.

    A reply that is too long is never sent, so the customer does not answer it.
    """
    waiting = conversation.waiting()
    if reply is None:
        return next((f for f in waiting if f.when.draft_waiting), None)
    if len(reply) > MAX_REPLY:
        return None
    return next((f for f in waiting if _is_met(reply, f, conversation, checks)), None)
