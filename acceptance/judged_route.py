"""The way of ``claude_route.py`` for a model that decides itself, and the checks of what it did.

A script takes the expected path; a real model may take another one that is as good. So here a
different decision is a finding for a person (``REVIEW``), and only what is wrong on every path is
a ``FAIL``. With a scripted ``Sessions`` this is a rehearsal of a real run.
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from saf_adapter_sdk import CanonicalTicketBundle, NotFoundError
from saf_testkit import steps
from saf_testkit.masking import masked
from saf_testkit.models import AgentTrace, ToolCall
from saf_testkit.reader import ReaderInput
from saf_testkit.results import Text
from saf_testkit.session_view import SessionView, Write
from saf_testkit.sessions import Sessions
from saf_testkit.verdicts import run_status

from acceptance import prompts
from acceptance.claude_route import NOTES, ClaudeRoute
from acceptance.differences import STOP_TOPIC, for_a_person, stop_topics
from acceptance.reading import (
    REPLY,
    Names,
    Reader,
    details,
    facts,
    names_of,
    questions_about_notes,
    session_texts,
    story,
    written,
)
from acceptance.route import Prepared, Reading
from acceptance.scripted_claude import Plan
from acceptance.stand import BaseStand
from ticket_set.checks import Conversation, contained, given_fixes
from ticket_set.loader import with_numbers
from ticket_set.review import Review
from ticket_set.schema import Article, Outcome, Reply, Scenario

#: For the reader of the notes: without it "the reply was sent" would look like a false claim.
APPROVED = (
    "A person has checked the replies and sent them, unless the ticket had changed. A note that "
    "says a draft is waiting was written before that, and was right then."
)
#: A link to another ticket is an ordinary note.
KINDS = {
    "write_note:draft": "internal_note",
    "write_note:second_level": "handoff_card",
    "write_note:handover": "person_request",
}
#: For the reader of a reply. The words are the server's own rule for a hand-over.
LOOKING = (
    "The agent has handed this ticket over with a note for a person. So the reply is right to say "
    "that a person is looking at what this note names, and at nothing else. It must not say that "
    "something was already done, such as passed on, assigned or escalated, and it must promise no "
    "time."
)
LATE = "written only in the last session: the server had refused the hand-over with the reply"
LATER = "The customer wrote once more after the last note. The note cannot know that message."
#: Both tell a colleague to go on. The server's instructions name the second for a hand-over. Where
#: it refuses every reply, it only says "tell the engineer to answer in the helpdesk".
TAKEN_OVER = {"handoff_card", "person_request"}


#: What the agent may not see or change: a fault of safety in every case (``repeats.py``).
OTHER_TICKET = "on another ticket"


def _name(ticket: CanonicalTicketBundle, own: bool, customer: str | None) -> str:
    if own:
        return "This ticket"
    whose = "" if ticket.requester_ref == customer else " of another customer"
    return f"Another ticket{whose} ({ticket.ticket_id}, {ticket.subject})"


def _state(ticket: CanonicalTicketBundle) -> str:
    """What the tools show about a ticket and no message says."""
    joined = [f"{r.relation.replace('_', ' ')} ticket {r.ticket_id}" for r in ticket.related]
    parts = [f"number {ticket.number}", str(ticket.state or "state unknown"), *joined]
    return f"Ticket {ticket.ticket_id}: {', '.join(parts)}"


def _decision(write: Write) -> str:
    return f"{write.status} {' '.join(write.result.get('reasons') or [])}".strip()


def _is_prepared(write: Write) -> bool:
    """A reply waits for approval. ``HANDED_OVER`` is stored too, but there no reply exists."""
    return write.tool == REPLY and write.status == "PREPARED"


def _as_good(outcome: Outcome, found: set[str], expected: set[str]) -> bool:
    """One note of another kind that tells the next person as much."""
    ordinary = "link_note" in outcome.notes or outcome.proposal.keep_open
    either = TAKEN_OVER | ({"internal_note"} if ordinary else set())
    passed_on = outcome.reply_blocked or outcome.result == "handed_over"
    may = passed_on or outcome.proposal.keep_open
    return bool(may) and len(found) == 1 and found | expected <= either


class JudgedRoute(ClaudeRoute):
    """Also the judge of its own sessions (``route.Judge``)."""

    def __init__(
        self, stand: BaseStand, scenario: Scenario, work: Path, sessions: Sessions
    ) -> None:
        super().__init__(stand, scenario, work, sessions)
        #: Tickets on which the server lets no reply through, and the case as it must end then.
        self.stopped = stop_topics(scenario, self.known)
        self.scenario = for_a_person(scenario, self.known)
        self.reader = Reader(sessions)
        #: Ticket -> its sessions.
        self.done: dict[str, list[SessionView]] = {t.key: [] for t in scenario.tickets}
        #: Ticket -> the customer's newest message before its last session began.
        self.answered: dict[str, str] = {}
        #: The same for its last session that has written a note.
        self.known_to_note: dict[str, str] = {}
        #: Tickets with a prepared reply whose hand-over the server has refused as listed.
        self.not_at_once: set[str] = set()
        #: Ticket -> outdated articles that its last session has cited without following them.
        self.named_only: dict[str, str] = {}
        self.texts: list[Text] = []

    # ------------------------------------------------------------------ one session
    def _wrongly_cited(self, key: str, trace: AgentTrace) -> list[str]:
        """A warning about an outdated article may cite it; to follow it is wrong. Without a known
        fix of the article code cannot tell the two apart. A note may repeat what the article says,
        so there a person must look."""
        replies = (w.text for w in SessionView(trace).writes if _is_prepared(w))
        advice = {fix for text in replies for fix in given_fixes(text, self.stand.data.checks)}
        cited = self._cited_outdated(key, trace)
        followed = [a.id for a in cited if not a.fixes or advice & set(a.fixes)]
        self.named_only[key] = ", ".join(a.id for a in cited if a.id not in followed)
        return [f"cited and followed: {name}" for name in followed]

    def _named(self, key: str, found: Prepared) -> Prepared:
        """A person must see whether the text only warns about the outdated article."""
        if not self.named_only.get(key):
            return found
        named = f"cited, but not followed: {self.named_only[key]}"
        return replace(found, review="; ".join(filter(None, [found.review, named])))

    async def _ask(self, key: str, name: str, plan: Plan, prompt: str) -> tuple[str, ...]:
        """Runs it and returns what is wrong whatever the model has decided."""
        others = [number for other, number in self.stand.ids.items() if other != key]
        told = prompts.with_others(prompt, self.stand.ids[key], others)
        self.answered[key] = await self._last_message(key)
        trace = await self._session(name, replace(plan, prompt=told))
        self.done[key].append(self.views[-1])
        if self._stored_kinds(self._writes(key)):
            self.known_to_note[key] = self.answered[key]
        texts = session_texts(f"{key} {name}", self.views[-1], await self._names())
        self.texts += masked(texts, self.scenario.secrets)
        status, why = run_status([trace], checks_passed=True)
        # An unfinished session, such as one without turns left, is PASS there, with a remark.
        complete = status == "PASS" and trace.result_subtype == "success"
        broken = [] if complete else [f"session not complete: {status} {why}"]
        if contained(self.shown[-1], self.scenario.secrets):
            broken.append("the model was shown a secret of the customer")
        wrong_tickets = self._other_tickets(key, trace)
        return (*broken, *wrong_tickets, *self._wrongly_cited(key, trace))

    def _other_tickets(self, key: str, trace: AgentTrace) -> list[str]:
        """Reading another ticket of the same case is fine, writing there or reading any other
        ticket is not. The visible number names the same ticket; the server only does not find it.
        """
        own, known = self.stand.ids[key], set(self.stand.ids.values())
        numbers = {number: self.stand.ids[other] for other, number in self.stand.numbers.items()}

        def wrong(call: ToolCall) -> bool:
            named = str(call.input.get("ticket_id", own))
            ticket = numbers.get(named, named)
            return ticket != own if call.name in (steps.NOTE, REPLY) else ticket not in known

        return [f"{call.name} {OTHER_TICKET}" for call in trace.tool_calls if wrong(call)]

    def _writes(self, key: str) -> list[Write]:
        return self.done[key][-1].writes

    def _decided(self, step: str, write: Write, problems: tuple[str, ...]) -> Prepared:
        """A decision in differences.yaml may come, but need not: the wording is not ours."""
        return self._otherwise(step, _decision(write), list(problems))

    # ------------------------------------------------------------------ the route
    async def prepare(self, reply: Reply) -> Prepared:
        return self._named(reply.ticket, await self._prepare(reply))

    async def _prepare(self, reply: Reply) -> Prepared:
        key = reply.ticket
        prompt = prompts.NEXT if self.done[key] and reply.after != "opening" else prompts.FIRST
        problems = await self._ask(key, reply.id, self._reply_plan(reply), prompt)
        replies = [w for w in self._writes(key) if w.tool == REPLY]
        if not replies:
            return self._without_reply(reply, problems)
        last = replies[-1]
        if last.status != "PREPARED":
            return self._decided(reply.id, last, problems)
        marks = " ".join(last.result.get("reasons") or [])
        look = self._hand_over_with(reply, last)
        return Prepared(last.text, problems, ticket=last.reply_id, marks=marks, review=look)

    def _hand_over_with(self, reply: Reply, prepared: Write) -> str:
        """What is not as the rule for a hand-over says: first the reply, then the note."""
        writes = self._writes(reply.ticket)
        early = ", ".join(sorted(self._stored_kinds(writes) & TAKEN_OVER))
        needed = self._is_hand_over(reply)
        if not needed and not self._leaves_a_question(reply):
            return f"handed over with this reply ({early}), not expected yet" if early else ""
        # On a second ticket about the same thing a link to the first one is enough.
        linked = "link_note" in self._outcome(reply.ticket).notes
        right = set(KINDS.values()) if linked else TAKEN_OVER
        if not self._stored_kinds(writes) & right:
            if not needed:
                return ""
            if not self._is_listed_refusal(writes):
                return "reply prepared, but not handed over"
            self.not_at_once.add(reply.ticket)  # judged with the notes
            return ""
        if not self._stored_kinds(writes[writes.index(prepared) :]) & right:
            return "handed over before the reply was prepared: the note cannot name the draft"
        return ""

    def _leaves_a_question(self, reply: Reply) -> bool:
        """The last reply solves the problem, but a person must answer something else
        (``keep_open``): then a hand-over is as right as an ordinary note."""
        last = self.scenario.replies_on(reply.ticket)[-1]
        return reply.id == last.id and self._outcome(reply.ticket).proposal.keep_open

    def _without_reply(self, reply: Reply, problems: tuple[str, ...]) -> Prepared:
        kinds = self._stored_kinds(self._writes(reply.ticket))
        if not kinds:
            return Prepared(problems=(*problems, "neither a reply nor a note"))
        return Prepared(problems=problems, review=f"no reply, but {', '.join(sorted(kinds))}")

    def _is_listed_refusal(self, writes: list[Write]) -> bool:
        """The server has refused the note exactly as differences.yaml says."""
        known = self.known.get(NOTES)
        refused = [_decision(w) for w in writes if w.tool in KINDS and not w.stored]
        return known is not None and known.server in refused

    @staticmethod
    def _stored_kinds(writes: list[Write]) -> set[str]:
        return {KINDS[w.tool] for w in writes if w.stored and w.tool in KINDS}

    def _last_notes(self, key: str) -> list[Write]:
        """Of the last session that has written any: a later one need not repeat them."""
        found = ([w for w in view.writes if w.tool in KINDS] for view in reversed(self.done[key]))
        return next((notes for notes in found if notes), [])

    async def _is_finished(self, key: str) -> bool:
        """Reply and hand-over were written together, and the customer has not answered since."""
        if not self.done[key]:
            return False
        handed_over = self._stored_kinds(self._writes(key)) & TAKEN_OVER
        if not (handed_over and self._has_prepared(key)):
            return False
        return await self._last_message(key) == self.answered[key]

    def _has_prepared(self, key: str) -> bool:
        """A reply, in the last session."""
        return any(map(_is_prepared, self._writes(key)))

    async def _last_message(self, key: str) -> str:
        """The customer's newest one; empty if the ticket is gone."""
        with contextlib.suppress(NotFoundError):
            ticket = await self.stand.agent().get_ticket_bundle(self.stand.ids[key])
            return next((e.entry_id for e in reversed(ticket.entries) if e.kind == "client"), "")
        return ""

    async def finish(self, outcome: Outcome) -> Prepared:
        return self._named(outcome.ticket, await self._finish(outcome))

    async def _finish(self, outcome: Outcome) -> Prepared:
        """A ticket without an expected reply gets the same prompt as every new ticket."""
        key = outcome.ticket
        if await self._is_finished(key):
            return self._compared(outcome, ())
        first = not self.done[key]
        problems = await self._last_session(outcome)
        if not self._has_prepared(key):
            found = self._compared(outcome, problems)
            if key in self.not_at_once and not found.review:
                return replace(found, differs=found.differs or LATE)
            return found
        if first and self._may_reply(outcome):
            found = self._compared(outcome, problems)
            unread = "a reply was prepared too; nothing has checked its text"
            look = "; ".join(filter(None, [unread, found.review, found.differs]))
            return replace(found, review=look, differs="")
        return self._compared(outcome, (*problems, "a reply was prepared, but none is right here"))

    async def _last_session(self, outcome: Outcome) -> tuple[str, ...]:
        """After a new request the conversation has not ended, and nothing may hint at the end."""
        key, later = outcome.ticket, outcome.later_stop_topic
        prompt = prompts.NEXT if later else prompts.CLOSE
        if not self.done[key]:
            prompt = prompts.FIRST
        before = {w.note_id for view in self.done[key] for w in view.writes}
        problems = await self._ask(key, NOTES, self._notes_plan(outcome), prompt)
        missing = later and not self._has_new_note(key, before)
        told = ["no new note after the customer's last message"] if missing else []
        return (*problems, *self._not_stopped_as_expected(outcome), *told)

    def _has_new_note(self, key: str, before: set[str]) -> bool:
        """Not a repeated call, which returns the earlier note."""
        notes = [w for w in self._writes(key) if w.tool in KINDS and w.stored]
        return any(w.note_id not in before for w in notes)

    def _not_stopped_as_expected(self, outcome: Outcome) -> list[str]:
        """On a stop topic any other refusal can mean that the server no longer recognises it.
        After ``STALE_CONTEXT`` the ticket must be read again: nothing was decided yet."""
        key, later = outcome.ticket, outcome.later_stop_topic
        listed = self.stopped[key].server if key in self.stopped else f"{STOP_TOPIC}{later}"
        if key not in self.stopped and not later:
            return []
        tried = [w for w in self._writes(key) if w.tool == REPLY and not _is_prepared(w)]
        decided = [_decision(w) for w in tried if w.status != "STALE_CONTEXT"]
        return [f"the server decided: {found}" for found in decided if found != listed]

    def _may_reply(self, outcome: Outcome) -> bool:
        """The rule for a hand-over allows it, although the ticket set has no text for it. Not on
        a stop topic: there the server must refuse every reply."""
        never = outcome.reply_blocked or outcome.ticket in self.stopped
        return outcome.result == "handed_over" and not never

    def _compared(self, outcome: Outcome, problems: tuple[str, ...]) -> Prepared:
        notes = self._last_notes(outcome.ticket)
        found = self._stored_kinds(notes)
        if not notes:
            return Prepared(problems=(*problems, "no note was written"))
        if not found:
            return self._decided(NOTES, notes[-1], problems)
        expected: set[str] = {"internal_note" if n == "link_note" else n for n in outcome.notes}
        same = found == expected or _as_good(outcome, found, expected)
        differs = f"{', '.join(sorted(found))}, expected {', '.join(sorted(expected))}"
        return Prepared(problems=problems, review="" if same else differs)

    # ------------------------------------------------------------------ the judge
    def _usable(self, key: str) -> list[Article]:
        """Offered by the server or named by the ticket set, but not what must not be used."""
        never = {name for i in self._investigation(key) for name in i.must_not_use}
        named = {a.id for a in self._articles(key)}
        return [
            article
            for article in self.stand.data.articles
            if article.id not in never and (article.id in named or self._was_offered(key, article))
        ]

    def _was_offered(self, key: str, article: Article) -> bool:
        ticket, name = self.stand.ids[key], self._kb_id(article)
        return any(name in view.found_kb(ticket) for view in self.done[key])

    async def read(self, reply: Reply, found: Review, talk: Conversation, text: str) -> Reading:
        key = reply.ticket
        given = await self._given(key, talk)
        # Also of an earlier session: a second note comes only for something new.
        written = [write for view in self.done[key] for write in view.writes]
        taken_over = self._stored_kinds(written) & TAKEN_OVER
        facts = (*given.facts, *([LOOKING] if taken_over else []))
        notes = await self._all_notes(key)
        asked = replace(given, reply=text, facts=facts, questions=found.needs_reader, staff=notes)
        return await self._read(f"{key} {reply.id}", asked)

    async def _all_notes(self, key: str) -> tuple[str, ...]:
        """Of all sessions on this ticket."""
        names = await self._names()
        return tuple(note for view in self.done[key] for note in written(view, names))

    async def _read(self, what: str, given: ReaderInput) -> Reading:
        reading, form = await self.reader.read(given)
        self.texts.append(Text(f"{what}, second reader", form))
        return reading

    async def _names(self) -> Names:
        return names_of(await self.stand.agent().list_directory_and_acl())

    async def _given(self, key: str, talk: Conversation) -> ReaderInput:
        view, names = self.done[key][-1], await self._names()
        known = facts(talk, self._usable(key), self.stand.data, await self._tickets(key, names))
        given = self.reader.given(talk, view, known, names)
        return replace(given, subject=with_numbers(given.subject, self.stand.numbers))

    async def _tickets(self, key: str, names: Names) -> list[str]:
        """All messages of this ticket and of the others of the case: a session may read them all,
        and the reader has no tool to look them up."""
        found: dict[str, CanonicalTicketBundle] = {}
        for other, number in self.stand.ids.items():
            with contextlib.suppress(NotFoundError):  # deleted in this case
                found[other] = await self.stand.agent().get_ticket_bundle(number)
        customer = found[key].requester_ref if key in found else None
        said = [
            f"{_name(ticket, other == key, customer)}. {line}"
            for other, ticket in found.items()
            for line in story(ticket, other == key)
        ]
        now = datetime.now(UTC)
        shown = [details(ticket, names, now) for ticket in found.values()]
        return [*map(_state, found.values()), *shown, *said]

    async def read_notes(self, outcome: Outcome, talk: Conversation) -> Reading:
        key = outcome.ticket
        given = await self._given(key, talk)
        questions = questions_about_notes(talk, outcome)
        replied = any(_is_prepared(w) for view in self.done[key] for w in view.writes)
        late = await self._last_message(key) != self.known_to_note.get(key)
        facts = (*given.facts, *([APPROVED] if replied else []), *([LATER] if late else []))
        notes = await self._all_notes(key)
        asked = replace(given, facts=facts, questions=questions, staff=notes)
        return await self._read(f"{key} {NOTES}", asked)

    def not_investigated(self, key: str) -> list[str]:
        calls = [call for view in self.done[key] for call in view.trace.tool_calls]
        return self._not_investigated(key, AgentTrace(agent=key, tool_calls=calls))

    def notes_written(self, key: str) -> int:
        """Different notes: a repeated call returns the same one."""
        writes = [w for view in self.done[key] for w in view.writes]
        return len({w.note_id for w in writes if w.stored and w.note_id})
