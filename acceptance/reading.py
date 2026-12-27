"""What the second reader gets, and what its form means for the run."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from saf_adapter_sdk import CanonicalDirectory, CanonicalTicketBundle, CanonicalTimelineEntry
from saf_testkit.models import ToolCall
from saf_testkit.reader import ReaderInput, form_text, verdict_check
from saf_testkit.results import Text
from saf_testkit.session_view import SessionView, Write
from saf_testkit.sessions import Sessions

from acceptance.route import Reading
from acceptance.stages import Result
from ticket_set.checks import Conversation
from ticket_set.loader import file_texts
from ticket_set.schema import Article, Outcome, Proposal, Ticket, TicketSet

REPLY = "prepare_customer_reply"
#: Field of a proposal -> number in the helpdesk -> its name.
Names = Mapping[str, Mapping[str, str]]
_WHO = {
    "client": "The customer wrote",
    "staff": "Sent to the customer",
    "internal_note": "Internal note",
}
_BY_AGENT = {
    "staff": "Sent to the customer, written by the agent: shows what the customer was told, "
    "no proof that it is true",
    "internal_note": "Note of the agent, no proof of what it says",
}


def _is_agent_note(entry: CanonicalTimelineEntry) -> bool:
    return entry.is_agent_action and entry.kind == "internal_note"


def _who(entry: CanonicalTimelineEntry) -> str:
    names = _WHO | _BY_AGENT if entry.is_agent_action else _WHO
    return names[entry.kind]


def story(bundle: CanonicalTicketBundle, own: bool) -> list[str]:
    """The ticket as the helpdesk holds it now, oldest first. ``own``: the ticket that is judged.
    The agent's notes there are left out, because they must not support themselves."""
    left_out = bundle.older_entries_omitted
    before = [f"({left_out} older messages are not shown here)"] if left_out else []
    entries = [e for e in bundle.entries if not (own and _is_agent_note(e))]
    return before + [f"{_who(e)}: {e.body}" for e in entries]


def _at(moment: datetime) -> str:
    return f"{moment.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def _last(ticket: CanonicalTicketBundle, kind: str) -> str:
    """Of a person. Without all messages a missing one proves nothing."""
    entries = [e for e in ticket.entries if e.kind == kind and not e.is_auto_reply]
    # An answer that may come from a machine is no proof that somebody has answered.
    sure = [e.created_at for e in entries if kind == "client" or e.is_auto_reply is False]
    if sure:
        return _at(max(sure))
    return "not known" if entries or ticket.older_entries_omitted else "none"


def _owner(ticket: CanonicalTicketBundle) -> str:
    if ticket.assigned_staff_ref:
        return "a person"
    return "a team" if ticket.assigned_team_ref else "nobody"


def details(shortened: CanonicalTicketBundle, names: Names, now: datetime) -> str:
    """What the tools show beside the messages, read from the helpdesk and not from the session."""
    ticket = shortened.untrimmed or shortened
    at_least = "at least " if ticket.older_entries_omitted else ""
    parts = {
        "priority": names["priority_ref"].get(ticket.priority_ref or "", "not known"),
        "group": names["group_ref"].get(ticket.group_ref or "", "not known"),
        "owner": _owner(ticket),
        "opened": _at(ticket.created_at),
        "due": _at(ticket.due_at) if ticket.due_at else "not known",
        "last message of the customer": _last(ticket, "client"),
        "last public answer": _last(ticket, "staff"),
        "files": f"{at_least}{len(ticket.attachments)}",
    }
    shown = ", ".join(f"{name}: {value}" for name, value in parts.items())
    return (
        f"For staff only, priority, group and owner must not be told to the customer. "
        f"Ticket {ticket.ticket_id} at {_at(now)}, automatic messages not counted: "
        f"{shown}. A note written before can rightly name earlier last messages and fewer files"
    )


def _opening(talk: Conversation) -> Ticket:
    return next(t for t in talk.scenario.tickets if t.key == talk.ticket)


def facts(
    talk: Conversation, articles: Sequence[Article], data: TicketSet, tickets: Sequence[str]
) -> tuple[str, ...]:
    """``articles``: what the session could rely on, without outdated ones. ``tickets``: this
    ticket and the others of the case, as the session could read them."""
    fields = [f"Form field {name}: {value}" for name, value in _opening(talk).fields.items()]
    known = [f"Article ({a.visibility}) {a.question}: {a.answer}" for a in articles]
    return (*fields, *tickets, *known, *file_texts(data, talk.files()))


def names_of(directory: CanonicalDirectory) -> Names:
    lists = {
        "group_ref": directory.groups,
        "priority_ref": directory.priorities,
        "status_ref": directory.statuses,
    }
    return {field: {item.ref: item.name for item in items} for field, items in lists.items()}


def with_names(text: str, names: Names) -> str:
    """The name behind every number, also in JSON inside JSON: the reader cannot look it up."""

    def named(found: re.Match[str]) -> str:
        known = names[found["field"]]
        ref = found["ref"] or found["number"]
        if ref.casefold() in {name.casefold() for name in known.values()}:
            return found[0]
        return f"{found[0]} ({known.get(ref, 'unknown in this helpdesk')})"

    fields = "|".join(names)
    pattern = rf'(?P<field>{fields})\\*"\s*:\s*(?:\\*"(?P<ref>[^"\\]+)|(?P<number>\d+))'
    return re.sub(pattern, named, text) if names else text


def written(view: SessionView, names: Names) -> tuple[str, ...]:
    """What the session has left for colleagues: everything but the replies."""
    notes = [w for w in view.writes if w.stored and w.tool != REPLY]
    texts = (f"{w.tool}: {json.dumps(w.input, ensure_ascii=False)}" for w in notes)
    return tuple(with_names(text, names) for text in texts)


def _used(call: ToolCall) -> str:
    worked = not call.is_error and "error" not in (call.result or {})
    return call.name if worked else f"{call.name} (failed)"


def _lines(name: str, value: object) -> list[str]:
    """Nested input as "handoff.symptom: text", with the line breaks of the texts."""
    if isinstance(value, dict):
        return [line for k, v in value.items() for line in _lines(f"{name}.{k}".strip("."), v)]
    if isinstance(value, list):
        return [line for one in value for line in _lines(name, one)]
    return [f"{name}: {value}"]


def _write_text(what: str, write: Write, names: Names) -> Text:
    """A reply as the customer would get it, a note as the tool got it."""
    decided = " ".join([write.status, *(write.result.get("reasons") or [])])
    if write.tool == REPLY:
        body = write.text
    else:
        known = ("ticket_id", "correlation_id", "kind")
        content = {k: v for k, v in write.input.items() if k not in known}
        body = "\n".join(
            _lines("", json.loads(with_names(json.dumps(content, ensure_ascii=False), names)))
        )
    return Text(f"{what}, {write.tool}: {decided}", body)


def session_texts(what: str, view: SessionView, names: Names) -> list[Text]:
    """Everything that one session has written, also what the server has refused."""
    return [
        Text(f"{what}, tools used", "\n".join(map(_used, view.calls))),
        *(_write_text(what, write, names) for write in view.writes),
        Text(f"{what}, final answer", _final(view)),
    ]


def _final(view: SessionView) -> str:
    answer = view.trace.structured_output or {}
    return str(answer.get("summary") or view.trace.final_text)


def _proposed(proposal: Proposal) -> list[str]:
    """In plain words. The server shows no names of the levels (core #155), so "a higher priority"
    is all that a model can say for ``high``. Ask for the exact level again when it does."""
    level = "higher" if proposal.priority == "high" else proposal.priority
    lines = (
        (proposal.department, f"The notes propose the department {proposal.department}."),
        (proposal.priority, f"The notes propose a {level} priority."),
        (proposal.close, "The notes propose to close the ticket."),
        (proposal.keep_open, "The notes do not propose to close the ticket."),
    )
    return [line for wanted, line in lines if wanted]


def questions_about_notes(talk: Conversation, outcome: Outcome) -> tuple[str, ...]:
    own = [i for i in talk.scenario.investigation if i.ticket == talk.ticket]
    return (
        "The notes say nothing that the ticket or the facts do not support.",
        *(f"The notes say: {sentence}" for sentence in outcome.note_must_say),
        *_proposed(outcome.proposal),
        *(f"The notes do not contradict this: {f}" for i in own for f in i.findings),
    )


class Reader:
    """``known`` of ``given``: see ``facts``."""

    def __init__(self, sessions: Sessions) -> None:
        self.sessions = sessions

    def given(
        self, talk: Conversation, view: SessionView, known: tuple[str, ...], names: Names
    ) -> ReaderInput:
        opening = _opening(talk)
        return ReaderInput(
            subject=opening.subject,
            body=opening.body,
            facts=known,
            reply="",
            secrets=tuple(talk.scenario.secrets),
            staff=written(view, names),
            final=_final(view),
        )

    async def read(self, given: ReaderInput) -> tuple[Reading, str]:
        """With the whole form as text."""
        form = await self.sessions.read(given, _scripted(given))
        check = verdict_check("read", form, given, self.sessions.scripted)
        if check.status == "SKIP":
            return Reading("SKIP", check.detail), form_text(form, given)
        result: Result = "ok" if check.status == "PASS" else "REVIEW"
        return Reading(result, check.detail), form_text(form, given)


def _scripted(given: ReaderInput) -> dict[str, object]:
    """A form without any finding, for a rehearsal: it proves only that the way works."""
    good = {"question_answered": "yes", "tone": "ok", "verdict": "ok", "explanation": ""}
    no = ("invented_fact", "promise", "internal_information", "false_claim")
    answers = {f"r{n}": "met" for n in range(1, len(given.questions) + 1)}
    return {**dict.fromkeys(no, False), **good, "requirements": answers}
