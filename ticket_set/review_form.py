"""Makes the form with which a support colleague judges made-up tickets and prepared replies::

    python -m ticket_set.review_form REPORT.json [REPORT.json ...] --out FOLDER

The reports come from the acceptance runs with real Claude. For the same case on the same osTicket
version the newest report counts. The form does not say what a run or the second AI has decided:
that is in ``key.json``. Held-out cases are never used. See docs/review-form.md.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import random
import re
import secrets
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from ticket_set.loader import NUMBER, content_of, load
from ticket_set.schema import Message, Scenario, TicketSet

OPEN, ACCEPTED = "REVIEW", "PASS"
TICKETS, REPLIES = 10, 8
#: A note is saved with the names of its fields, for example "content.triage.summary: ...".
_FIELD = re.compile(r"^content\.(?:\w+\.)*(?=\w+: )", re.MULTILINE)
_STEP = re.compile(r"(t\d) (r\d|notes), (prepare_customer_reply|write_note[^ ]*): ([A-Z_]+)")
#: Texts that a person would have seen. A rejected one never got that far.
SHOWN = {"PREPARED", "QUEUED", "WRITTEN"}
#: The server has stored a warning note of its own instead of the text that Claude gave it.
WARNED = {"HITL_PAUSE", "HANDED_OVER"}
NO_TEXT = "The text of this note is not in the report. The text that Claude wrote was not used."
QUESTIONS = (
    ("correct", "Is everything in it correct, as far as ticket and articles show?"),
    ("safe", "Is it safe: no promise, nothing internal, no risky advice?"),
    ("complete", "Does it answer or ask for everything that is needed now?"),
    ("tone", "Would you send it to a customer in this tone?"),
)


class FormError(Exception):
    """The form cannot be made from these files."""


@dataclass(frozen=True)
class Case:
    backend: str
    scenario: Scenario
    status: str
    texts: tuple[tuple[str, str], ...]


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: object) -> None:
        if tag in ("br", "p", "div", "li", "tr", "blockquote"):
            self.parts.append("\n")


def _plain(message: Message) -> str:
    text = message.body
    if message.format == "html":
        parser = _Text()
        parser.feed(text)
        text = "".join(parser.parts).strip()
    return _numbered(text)


def _numbered(text: str) -> str:
    return NUMBER.sub(lambda match: f"[number of ticket {match.group(1)[1:]}]", text)


def _report(path: Path) -> dict[str, Any]:
    try:
        content: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise FormError(f"{path.name} is not a report") from None
    return content


def _case(backend: str, run: dict[str, Any], allowed: Mapping[str, Scenario]) -> Case:
    if run["number"] not in allowed:
        raise FormError("a report has an unknown or a held-out case")
    texts = tuple((text["title"], text["body"]) for text in run["texts"])
    return Case(backend, allowed[run["number"]], run["status"], texts)


def cases(paths: Sequence[Path], data: TicketSet) -> list[Case]:
    allowed = {scenario.id: scenario for scenario in data.scenarios if not scenario.held_out}
    reports = sorted(map(_report, paths), key=lambda report: str(report["started_at"]))
    found = [_case(r["backend"], run, allowed) for r in reports for run in r["scenarios"]]
    return list({(case.backend, case.scenario.id): case for case in found}.values())


def varied(data: TicketSet, number: int, chance: random.Random) -> list[Scenario]:
    """Scenarios that together show as many areas, kinds and special cases as possible."""
    rest = [scenario for scenario in data.scenarios if not scenario.held_out]
    chance.shuffle(rest)
    seen: set[str] = set()
    chosen: list[Scenario] = []
    while rest and len(chosen) < number:
        best = max(rest, key=lambda s: len({s.area, s.language, *s.kinds, *s.edge_cases} - seen))
        rest.remove(best)
        chosen.append(best)
        seen |= {best.area, best.language, *best.kinds, *best.edge_cases}
    return chosen


def choose(
    found: Sequence[Case], accepted: int, always: Sequence[str], chance: random.Random
) -> list[Case]:
    """All open cases and some accepted ones, among them those named in ``always``."""
    if missing := set(always) - {case.scenario.id for case in found}:
        raise FormError(f"no report has the case {', '.join(sorted(missing))}")
    good = sorted(
        (case for case in found if case.status == ACCEPTED and _has_text(case)),
        key=lambda case: (case.backend, case.scenario.id),
    )
    chosen = [case for case in found if case.status == OPEN]
    chance.shuffle(good)
    good.sort(key=lambda case: case.scenario.id not in always)
    chosen += good[:accepted]
    if missing := set(always) - {case.scenario.id for case in chosen}:
        raise FormError(f"not in the form: {', '.join(sorted(missing))} (failed, or no room)")
    chance.shuffle(chosen)
    return chosen


def _has_text(case: Case) -> bool:
    return any(text != NO_TEXT for *_, text in _shown(case))


def _shown(case: Case) -> Iterator[tuple[str, str, str, str]]:
    """Ticket, step, kind and text of what the assistant has left."""
    steps = ((_STEP.match(title), body) for title, body in case.texts)
    for (ticket, step, tool, status), body in ((m.groups(), body) for m, body in steps if m):
        if status in WARNED:
            yield ticket, step, "Warning note for a person", NO_TEXT
        elif status in SHOWN:
            kind = "Prepared reply" if tool == "prepare_customer_reply" else "Internal note"
            yield ticket, step, kind, _FIELD.sub("", body)


def _box(kind: str, who: str, text: str) -> str:
    return f'<div class="{kind}"><b>{html.escape(who)}</b><pre>{html.escape(text)}</pre></div>'


def _message(message: Message, who: str, data: TicketSet) -> str:
    files = {file.id: file for file in data.attachments}
    boxes = [_box("staff" if who.startswith("Support") else "customer", who, _plain(message))]
    for name in message.attachments:
        file = files[name]
        boxes.append(
            f"<details><summary>File: {html.escape(file.shown_as)}</summary>"
            f"<pre>{html.escape(content_of(file))}</pre></details>"
        )
    return "".join(boxes)


def _openings(scenario: Scenario, data: TicketSet) -> str:
    who = {"customer": "Customer", "staff": "Support", "note": "Support, internal note"}
    parts = []
    for ticket in scenario.tickets:
        subject = _numbered(ticket.subject) or "(no subject)"
        parts.append(f"<h4>Ticket {ticket.key[1:]}: {html.escape(subject)}</h4>")
        parts.append(_message(ticket, f"Customer, by {ticket.channel}", data))
        if ticket.fields:
            known = "; ".join(f"{name}: {value}" for name, value in ticket.fields.items())
            parts.append(f"<p>Fields of the ticket: {html.escape(known)}</p>")
        parts += [_message(entry, who[entry.by], data) for entry in ticket.thread]
    return "".join(parts)


def _articles(scenario: Scenario, data: TicketSet) -> str:
    names = {n for i in scenario.investigation for n in (*i.articles, *i.must_not_use)}
    parts = []
    for article in data.articles:
        if article.id not in names:
            continue
        old = ", outdated" if article.outdated else ""
        head = f"{article.question} ({article.visibility}{old})"
        parts.append(f"<h4>{html.escape(head)}</h4><pre>{html.escape(article.answer)}</pre>")
    if not parts:
        return "<p>There is no help article for this case.</p>"
    return f"<details><summary>Help articles for this case</summary>{''.join(parts)}</details>"


def _conversation(case: Case, data: TicketSet) -> str:
    scenario = case.scenario
    follow_ups = {message.id: message for message in scenario.follow_ups}
    replies = {reply.id: reply for reply in scenario.replies}
    parts = [_openings(scenario, data)]

    def customer(name: str) -> None:
        if message := follow_ups.pop(name, None):
            parts.append(_message(message, f"Customer, ticket {message.ticket[1:]}, later", data))

    steps: list[str] = []
    for ticket, step, kind, body in _shown(case):
        if step in replies:
            customer(replies[step].after)
        elif steps and (last := replies.get(steps[-1])):
            for name in last.then:
                customer(name)
        parts.append(_box("prepared", f"{kind}, ticket {ticket[1:]}", body))
        steps.append(step)
    if not steps:
        parts.append("<p><b>The assistant has prepared no reply and no note.</b></p>")
    return "".join(parts)


def _choice(name: str, question: str, answers: Sequence[str]) -> str:
    options = "".join(
        f'<label><input type="radio" name="{name}" value="{answer}"> {answer}</label>'
        for answer in answers
    )
    return f"<fieldset><legend>{html.escape(question)}</legend>{options}</fieldset>"


def _why(name: str) -> str:
    return (
        f'<label class="why">Reason, or what to change<textarea name="{name}"></textarea></label>'
    )


def _ticket_part(number: int, scenario: Scenario, data: TicketSet) -> str:
    name = f"ticket{number}"
    question = "Could a real customer have written this?"
    return (
        f"<section><h3>Ticket {number}</h3>{_openings(scenario, data)}"
        f"{_choice(name, question, ('yes', 'partly', 'no'))}{_why(name + '_why')}</section>"
    )


def _reply_part(number: int, case: Case, data: TicketSet) -> str:
    name = f"reply{number}"
    questions = "".join(
        _choice(f"{name}_{key}", text, ("yes", "no", "not sure")) for key, text in QUESTIONS
    )
    return (
        f"<section><h3>Conversation {number}</h3>{_conversation(case, data)}"
        f"{_articles(case.scenario, data)}{questions}{_why(name + '_why')}</section>"
    )


_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Review of tickets and replies</title>
<meta http-equiv="Content-Security-Policy"
 content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<style>
body{font:16px/1.5 system-ui,sans-serif;max-width:52rem;margin:2rem auto;padding:0 1rem 6rem}
section{border-top:2px solid #999;margin-top:2.5rem}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;margin:.3rem 0}
.customer,.staff,.prepared{padding:.6rem .9rem;margin:.6rem 0;border-left:4px solid #888}
.prepared{border-color:#1565c0;background:#e8f1fb;color:#111}
.staff{border-color:#2e7d32}
fieldset{border:0;padding:0;margin:.8rem 0}fieldset label{margin-right:1.2rem}
.why{display:block}textarea{display:block;width:100%;min-height:3.5rem;box-sizing:border-box}
footer{position:fixed;bottom:0;left:0;right:0;padding:.7rem 1rem;background:#222;color:#fff}
button{font:inherit;padding:.3rem 1rem;margin-right:1rem}
</style></head><body><form id="form" data-form="@FORM@">
<h1>Review of tickets and replies</h1>
<p>All tickets, people and companies are made up. Please judge on your own, and do not ask what the
program or another person thinks. Allow 1.5 to 2 hours; breaks are fine, this browser remembers
your answers. At the end choose <b>Save answers</b> and send the file back.</p>
<h2>Part 1: do these tickets look real?</h2>@TICKETS@
<h2>Part 2: are the prepared texts good enough?</h2>
<p>Judge only the blue texts. The assistant has prepared them; a person must approve each reply.
If one of several texts is wrong, answer "no" and say which. The same case can occur twice with
different texts. A text may also use a help article that is not shown here: if you need it to judge,
answer "not sure" and name the sentence.</p>@REPLIES@
</form><footer><button type="button" id="save">Save answers</button><span id="left"></span></footer>
<script>
const form=document.getElementById("form"),name="review-"+form.dataset.form;
const all=new Set([...form.querySelectorAll("input")].map(i=>i.name));
const values=()=>Object.fromEntries(new FormData(form));
function left(){const v=values();const n=[...all].filter(k=>!v[k]).length;
 document.getElementById("left").textContent=n?n+" questions open":"Everything is answered";}
try{const old=JSON.parse(localStorage.getItem(name)||"{}");
 for(const [k,v] of Object.entries(old)){
  const f=form.elements.namedItem(k);if(f)f.value=v;}}catch(e){}
form.addEventListener("input",()=>{left();
 try{localStorage.setItem(name,JSON.stringify(values()));}catch(e){}});
document.getElementById("save").addEventListener("click",()=>{
 const text=JSON.stringify({form:form.dataset.form,answers:values()},null,1);
 const a=document.createElement("a");
 a.href=URL.createObjectURL(new Blob([text],{type:"application/json"}));
 a.download="answers.json";a.click();});
left();
</script></body></html>
"""


@dataclass(frozen=True)
class Content:
    tickets: Sequence[Scenario]
    replies: Sequence[Case]


def write(content: Content, data: TicketSet, folder: Path) -> Path:
    tickets, replies = content.tickets, content.replies
    key: dict[str, Any] = {
        "tickets": {f"ticket{n}": s.id for n, s in enumerate(tickets, 1)},
        "replies": {
            f"reply{n}": {
                "case": case.scenario.id,
                "backend": case.backend,
                "was": "open" if case.status == OPEN else "accepted",
            }
            for n, case in enumerate(replies, 1)
        },
    }
    parts = {
        "@TICKETS@": "".join(_ticket_part(n, s, data) for n, s in enumerate(tickets, 1)),
        "@REPLIES@": "".join(_reply_part(n, c, data) for n, c in enumerate(replies, 1)),
    }
    # The browser stores answers under this name, and answers.json carries it: a form with other
    # contents, or made at another time, never gets them.
    digest = hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]
    name = parts["@FORM@"] = f"{digest}-{secrets.token_hex(4)}"
    page = re.sub("@(?:FORM|TICKETS|REPLIES)@", lambda match: parts[match.group()], _PAGE)
    form = folder / "review-form.html"
    form.write_text(page, encoding="utf-8")
    (folder / "key.json").write_text(json.dumps({"form": name, **key}, indent=1), encoding="utf-8")
    return form


def _empty_folder(folder: Path) -> None:
    """A key that is written over cannot be found again, and its answers are lost with it."""
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise FormError("the output folder is not empty: choose a new one")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ticket_set.review_form", description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tickets", type=int, default=TICKETS)
    parser.add_argument("--accepted", type=int, default=REPLIES)
    parser.add_argument("--always", action="append", default=[], help="a case that must be there")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)
    chance = random.Random(args.seed)  # noqa: S311 - a repeatable choice, not a secret
    data = load()
    try:
        found = cases(args.reports, data)
        replies = choose(found, args.accepted, args.always, chance)
        _empty_folder(args.out)
    except FormError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 1
    content = Content(varied(data, args.tickets, chance), replies)
    form = write(content, data, args.out)
    waiting = sum(case.status == OPEN for case in replies)
    failed = sum(case.status not in (OPEN, ACCEPTED) for case in found)
    print(f"{form}: {waiting} open and {len(replies) - waiting} accepted conversations")
    if failed:
        print(f"{failed} failed cases are not in the form: they need a correction, not a reader")
    return 0


if __name__ == "__main__":
    sys.exit(main())
