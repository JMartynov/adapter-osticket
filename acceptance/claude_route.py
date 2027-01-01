"""The way of a reply through the product: a session of the real Claude Code CLI, the MCP server,
the core's checks, its scripted test approver and the connector.

The model is a script behind a fake API on 127.0.0.1, unless ``Sessions`` is made for real ones
(judged_route.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
from collections.abc import Collection
from pathlib import Path
from typing import Any

import yaml
from saf_core.replies import cli
from saf_testkit import steps
from saf_testkit.models import BASE_TOOLS, AgentTrace
from saf_testkit.session_view import SessionView
from saf_testkit.sessions import Job, Sessions
from saf_testkit.verdicts import run_status

from acceptance.agent import handover_lines
from acceptance.differences import load_differences
from acceptance.route import SENT, Prepared
from acceptance.scripted_claude import Args, Plan, ScriptedClaude, Write
from acceptance.stand import BaseStand
from ticket_set.checks import contained
from ticket_set.schema import Article, Investigation, Outcome, Reply, Scenario

POLICY = Path(__file__).with_name("policy.yaml")
TENANT = "acceptance"
INTERNAL = "osticket-internal"
REPLY_TOOLS = {"prepare_customer_reply"}
#: Why the core stops a reply when the customer has written meanwhile.
CUSTOMER_WROTE = "conversation_changed new_message ticket_version_changed"
#: The server's code for a ticket that is not in ``mcp.test_ticket_allowlist``.
NOT_IN_ALLOWLIST = "TICKET_NOT_IN_TEST_ALLOWLIST"
#: The step that writes the notes, in differences.yaml.
NOTES = "notes"
#: The server has written the note.
WRITTEN = {"WRITTEN", "DRY_RUN", "HITL_PAUSE", "QUEUED"}


class ClaudeRoute:
    def __init__(
        self, stand: BaseStand, scenario: Scenario, work: Path, sessions: Sessions | None = None
    ) -> None:
        self.stand = stand
        self.scenario = scenario
        self.work = work
        self.sessions = sessions or Sessions(work)
        self.sessions.work = work
        self.files = any("open_ticket_file:content" in i.tools for i in scenario.investigation)
        self.views: list[SessionView] = []
        self.known = load_differences().get(scenario.id, {})
        #: Tickets whose notes were written together with the last reply -> what was refused.
        self.noted: dict[str, str] = {}
        #: Ticket -> ids of notes after which the customer has written again.
        self.followed: dict[str, set[str]] = {}
        #: Everything that the CLI has sent to the model.
        self.shown: list[str] = []

    def stopped_by(self, events: Collection[str]) -> str:
        """The core looks at the ticket before it compares versions, so a closed ticket has a
        reason of its own."""
        named = {"delete": "NotFoundError", "close": "ticket_closed"}
        return next((named[event] for event in events if event in named), CUSTOMER_WROTE)

    # ------------------------------------------------------------------ configuration
    def _config(self) -> Path:
        """Written for every session: the customers are known only after seeding."""
        scopes = {str(i): name for name, i in self.stand.seeding.departments.items()}
        config: dict[str, Any] = {
            "adapter": {
                "plugin": "osticket",
                "settings": {
                    "customer_replies": {"test_recipients": self.stand.recipients()},
                    "department_scopes": scopes,
                    "attachment_downloads_enabled": self.files,
                    "rate_limit": {
                        "requests_per_window": 100_000,
                        "window_sec": 1,
                        "max_concurrent_requests": 5,
                    },
                    **self.stand.connector_settings(),
                },
            },
            "core": {"policy_files": [POLICY.as_posix()], "kill_switch_file": "switch.yaml"},
            "mcp": {
                "tenant_id": TENANT,
                "acl_scopes": [*scopes.values(), INTERNAL],
                "staff_ref": f"staff_{self.stand.colleague}",
                # The tickets of this case. The visible numbers too: no tool finds a
                # ticket by its number, and a model that tries it must get that answer.
                "test_ticket_allowlist": sorted(
                    {*self.stand.ids.values(), *self.stand.numbers.values()}
                ),
            },
            "customer_replies": {
                "enabled": True,
                "database": (self.work / "replies.sqlite").as_posix(),
                "approver_file": (self.work / "approvers.json").as_posix(),
                "languages": ["en", "de", "fr"],
                "scripted_approver": {
                    "enabled": True,
                    "confirm_doubtful_on_emulator": self.stand.confirms_doubt,
                },
            },
        }
        if self.files:
            config["mcp"]["attachments"] = {"enabled": True, "closed_statuses": ["2", "3"]}
        switch = {"tenants": {TENANT: {"ai_enabled": True, "customer_replies_enabled": True}}}
        (self.work / "switch.yaml").write_text(yaml.safe_dump(switch), encoding="utf-8")
        path = self.work / "saf.yaml"
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        return path

    # ------------------------------------------------------------------ one session
    async def _session(self, name: str, plan: Plan) -> AgentTrace:
        await self.stand.numbers_are_no_foreign_ids()
        tools = BASE_TOOLS | REPLY_TOOLS | ({steps.FILE} if self.files else set())
        job = Job(
            name,
            plan.prompt,
            self._config(),
            server_tools=frozenset(tools),
            server_secrets=self.stand.server_secrets(),
            script=ScriptedClaude(plan),
        )
        view = await self.sessions.agent(job)
        self.shown.append("\n".join(view.model_saw))
        self.stand.reload()
        self.views.append(view)
        return view.trace

    def _investigation(self, key: str) -> list[Investigation]:
        return [i for i in self.scenario.investigation if i.ticket == key]

    def _articles(self, key: str) -> list[Article]:
        named = {a for i in self._investigation(key) for a in i.articles}
        return [a for a in self.stand.data.articles if a.id in named]

    def _plan(self, key: str, *writes: Write) -> Plan:
        """The searches use the questions of the articles: the server must offer them. Whether a
        model would search for the right words is not shown."""
        ticket = self.stand.ids[key]
        tools = {tool for i in self._investigation(key) for tool in i.tools}
        articles = self._articles(key)
        reads: list[tuple[str, Args]] = [
            ("search_knowledge", {"query": a.question}) for a in articles
        ]
        if "search_knowledge" in tools and not articles:
            reads = [("search_knowledge", {"query": self._subject(key)})]
        reads += [
            (tool, {"ticket_id": ticket})
            for tool in (
                "read_ticket:history",
                "read_ticket:customer",
                "read_ticket:times",
            )
            if tool in tools
        ]
        files = "open_ticket_file:content" in tools
        return Plan(ticket, tuple(reads), files, writes, self._public(key))

    def _subject(self, key: str) -> str:
        subject = next(t.subject for t in self.scenario.tickets if t.key == key)
        return subject or "question"

    def _public(self, key: str) -> tuple[str, ...]:
        """A reply may name only articles that customers can see."""
        found = [a for a in self._articles(key) if a.visibility == "public"]
        return tuple(self._kb_id(a) for a in found)

    def _kb_id(self, article: Article) -> str:
        return f"faq_{self.stand.articles[article.id]}"  # as the connector names it

    def _problems(self, key: str, trace: AgentTrace) -> list[str]:
        """What went wrong in the session, whatever the server has decided about the text."""
        status, why = run_status([trace], checks_passed=True)
        broken = [] if status == "PASS" else [f"session: {status} {why}"]
        # Only the tool: the text of an error can hold a message of the customer.
        broken += [f"{call.name} failed" for call in trace.tool_calls if call.is_error]
        if any(NOT_IN_ALLOWLIST in call.text for call in trace.tool_calls if call.is_error):
            broken.append(f"a ticket outside the test: {NOT_IN_ALLOWLIST}")
        if contained(self.shown[-1], self.scenario.secrets):
            broken.append("the model was shown a secret of the customer")
        return [*broken, *self._not_investigated(key, trace), *self._wrongly_cited(key, trace)]

    def _not_investigated(self, key: str, trace: AgentTrace) -> list[str]:
        wanted = {tool for i in self._investigation(key) for tool in i.tools}
        offered = _offered(trace)
        missing = [a.id for a in self._articles(key) if self._kb_id(a) not in offered]
        return [
            *(f"not used: {tool}" for tool in sorted(wanted - self._used(key, trace))),
            *(f"article not offered: {name}" for name in missing),
        ]

    def _used(self, key: str, trace: AgentTrace) -> set[str]:
        """A call that only failed has shown nothing."""
        return {call.name for call in SessionView(trace).succeeded(self.stand.ids[key])}

    def _wrongly_cited(self, key: str, trace: AgentTrace) -> list[str]:
        return [f"cited: {article.id}" for article in self._cited_outdated(key, trace)]

    def _cited_outdated(self, key: str, trace: AgentTrace) -> list[Article]:
        """Articles that must not be used on this ticket."""
        forbidden = {name for i in self._investigation(key) for name in i.must_not_use}
        cited = {name for call in trace.steps for name in _cited(call.input)}
        wrong = [a for a in self.stand.data.articles if a.id in forbidden]
        return [a for a in wrong if self._kb_id(a) in cited]

    # ------------------------------------------------------------------ the route
    def _reply_plan(self, reply: Reply) -> Plan:
        def arguments(ticket: Any) -> Args:
            return {
                "ticket_id": self.stand.ids[reply.ticket],
                "correlation_id": str(ticket.get("correlation_id")),
                "text": reply.example,
                "cited_kb_ids": list(self._public(reply.ticket)),
            }

        writes = [Write("prepare_customer_reply", arguments), *self._notes_with(reply)]
        return self._plan(reply.ticket, *writes)

    def _outcome(self, key: str) -> Outcome:
        return next(o for o in self.scenario.outcome if o.ticket == key)

    def _is_hand_over(self, reply: Reply) -> bool:
        """The last reply on a ticket that a person takes over."""
        last = self.scenario.replies_on(reply.ticket)[-1]
        return reply.id == last.id and self._outcome(reply.ticket).result == "handed_over"

    def _notes_with(self, reply: Reply) -> list[Write]:
        """On a hand-over reply and note belong together."""
        if not self._is_hand_over(reply):
            return []
        outcome = self._outcome(reply.ticket)
        return [self._note(outcome, kind) for kind in outcome.notes]

    def _remember_notes(self, reply: Reply, plan: Plan, trace: AgentTrace) -> None:
        """If the customer answers once more, a last session writes them again instead."""
        notes = plan.writes[1:]
        if notes and reply.then:
            self.followed[reply.ticket] = self._note_ids()
        elif notes:
            refused = [d for write in notes for d in _refused(trace, write.tool)]
            self.noted[reply.ticket] = "; ".join(refused)

    def _note_ids(self) -> set[str]:
        """Of the newest session. A repeated call returns the id of the note that is there."""
        writes = self.views[-1].writes if self.views else ()
        return {w.note_id for w in writes if w.stored and w.note_id}

    async def prepare(self, reply: Reply) -> Prepared:
        plan = self._reply_plan(reply)
        trace = await self._session(reply.id, plan)
        self._remember_notes(reply, plan, trace)
        problems = self._problems(reply.ticket, trace)
        calls = trace.calls("prepare_customer_reply")
        if not calls:
            return Prepared(problems=(*problems, "no reply was prepared"))
        answer = calls[-1].result or {}
        status, reasons = str(answer.get("status")), " ".join(answer.get("reasons", []))
        if reply.id in self.known or status != "PREPARED":
            return self._otherwise(reply.id, f"{status} {reasons}".strip(), problems)
        # What the server was given, not what the script should have said.
        text = str(calls[-1].input["text"])
        return Prepared(text, tuple(problems), ticket=answer["reply"]["reply_id"], marks=reasons)

    def _otherwise(self, step: str, decided: str, problems: list[str]) -> Prepared:
        """Only the decision that is written down for this step is accepted."""
        known = self.known.get(step)
        if known is None or known.server != decided:
            return Prepared(problems=(*problems, f"the server decided: {decided}"))
        return Prepared(problems=tuple(problems), differs=f"{decided} ({known.kind})")

    async def approve(self, prepared: Prepared) -> str:
        code, answer = await asyncio.to_thread(self._approve, str(prepared.ticket))
        self.stand.reload()
        if code == 0 and answer.get("state") == "SENT":
            return SENT
        return str(answer.get("error") or " ".join(answer.get("refused", [])) or answer)

    def _approve(self, reply_id: str) -> tuple[int, dict[str, Any]]:
        """``saf-cli reply test-approve``: it opens the helpdesk with its own connection."""
        written: list[str] = []
        errors = io.StringIO()
        arguments = ["reply", "test-approve", "--config", str(self.work / "saf.yaml")]
        with contextlib.redirect_stderr(errors), self.stand.approver_environment():
            code = cli.main([*arguments, "--reply-id", reply_id], cli.Console(write=written.append))
        return code, answer_of("".join(written), errors.getvalue())

    def _notes_plan(self, outcome: Outcome) -> Plan:
        return self._plan(outcome.ticket, *(self._note(outcome, kind) for kind in outcome.notes))

    async def finish(self, outcome: Outcome) -> Prepared:
        if outcome.ticket in self.noted:
            why = self.noted[outcome.ticket]
            return self._otherwise(NOTES, why, []) if why else Prepared()
        plan = self._notes_plan(outcome)
        trace = await self._session("notes", plan)
        problems = self._problems(outcome.ticket, trace)
        refused = [d for write in plan.writes for d in _refused(trace, write.tool)]
        if refused or NOTES in self.known:
            return self._otherwise(NOTES, "; ".join(refused) or "written", problems)
        earlier = self.followed.get(outcome.ticket, set()) - self._note_ids()
        return Prepared(problems=tuple(problems), earlier_notes=len(earlier))

    def _note(self, outcome: Outcome, kind: str) -> Write:
        lines = handover_lines(outcome)
        ticket = self.stand.ids[outcome.ticket]
        if kind == "person_request":
            content: Args = {"reason": "HITL_PAUSE", "summary": " ".join(lines)[:500]}
            return Write(steps.HANDOVER, lambda _: {"ticket_id": ticket, "content": content})
        step, content = (
            (steps.SECOND_LEVEL, self._handoff(outcome, lines))
            if kind == "handoff_card"
            else (steps.DRAFT, _triage(lines))
        )
        return Write(
            step,
            lambda opened: {
                "ticket_id": ticket,
                "correlation_id": str(opened.get("correlation_id")),
                "content": content,
            },
        )

    def _handoff(self, outcome: Outcome, lines: list[str]) -> Args:
        proposal, seeding = outcome.proposal, self.stand.seeding
        card = {
            "symptom": self._subject(outcome.ticket),
            "facts": [line[:200] for line in lines],
            "question_for_l2": "Please take over.",
        }
        patch: Args = {"handoff": card}
        if proposal.priority:
            patch["priority_ref"] = str(seeding.priorities[proposal.priority])
        if proposal.department:
            patch["group_ref"] = str(seeding.departments[proposal.department])
        return patch


def answer_of(written: str, errors: str) -> Args:
    """What the approval command answered. A refusal is the last line of the errors: a real
    osTicket can log warnings before it."""
    lines = errors.strip().splitlines()
    answer: Args = json.loads(written or (lines[-1] if lines else "{}"))
    return answer


def _triage(lines: list[str]) -> Args:
    return {"triage": {"topic": "other", "summary": " ".join(lines)[:500]}}


def _offered(trace: AgentTrace) -> set[str]:
    """The articles that the server's search has returned."""
    answers = [call.result or {} for call in trace.calls("search_knowledge")]
    return {str(found.get("kb_id")) for a in answers for found in a.get("results", [])}


def _refused(trace: AgentTrace, tool: str) -> list[str]:
    """Only status and reasons: the rest of the answer can hold text of the ticket."""
    answers = [call.result or {} for call in trace.calls(tool)]
    refused = [a for a in answers if a.get("status") not in WRITTEN]
    decided = [" ".join([str(a.get("status")), *(a.get("reasons") or [])]) for a in refused]
    return decided if answers else [f"{tool} was not called"]


def _cited(given: Args) -> list[str]:
    """The articles that a reply or a note cites: a note in its content or in its draft."""
    content = steps.as_object(given.get("content"))
    places = (given, content, steps.as_object(content.get("draft")))
    return [str(name) for place in places for name in place.get("cited_kb_ids") or []]
