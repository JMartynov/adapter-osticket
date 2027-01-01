"""Plays one scenario along its expected path and records every stage.

ticket arrives -> agent prepares a reply -> code checks it -> approver sends -> customer answers ->
notes -> end state -> cleaning. How a reply is prepared and sent is the work of a route (route.py).
A draft with a finding is not sent. Only a reader can pass a reply, so that stage is ``SKIP`` here,
never ``ok``.
"""

from __future__ import annotations

from collections.abc import Awaitable
from dataclasses import dataclass, replace

from saf_adapter_sdk import NotFoundError, ReplyNotPossibleError
from saf_testkit.sessions import ClaudeStop
from saf_testkit.usage import UsagePause

from acceptance.arrival import differences, seen, thread_of, thread_problems
from acceptance.end_state import Talk, end_problems, unfinished_problems
from acceptance.route import ONLY_A_PERSON, SENT, Judge, Prepared, Reading, Route, refusal_of
from acceptance.stages import NOT_PLAYED, Played, Result, Stage, blocked_stage, missing_stages
from acceptance.stand import BaseStand
from saf_adapter_osticket import wire
from ticket_set.checks import Conversation, next_follow_up
from ticket_set.loader import with_numbers
from ticket_set.review import review
from ticket_set.schema import FollowUp, Outcome, Reply, Scenario


@dataclass
class _Run:
    scenario: Scenario
    stand: BaseStand
    route: Route
    played: Played
    talks: dict[str, Talk]
    judge: Judge | None = None

    def conversation(self, key: str) -> Conversation:
        return Conversation(self.scenario, key, self.talks[key].used)

    # -------------------------------------------------------------- arrival
    async def arrived(self) -> None:
        for ticket in self.scenario.tickets:
            found, omitted = await seen(self.stand, ticket.key)
            problems = thread_problems(thread_of(ticket), found, omitted, self.stand)
            subject = (
                await self.stand.agent().get_ticket_bundle(self.stand.ids[ticket.key])
            ).subject
            if subject != with_numbers(ticket.subject, self.stand.numbers):
                problems.append("another subject")
            text = "\n".join(message.text for message in found)
            problems += [f"not readable: {t}" for t in ticket.kept_texts if t not in text]
            self.played.add(ticket.key, "ticket arrives", problems)

    async def others_act(self, at: str) -> None:
        for action in self.scenario.staff_actions:
            if action.at == at:
                await self.stand.staff_acts(action)
                if action.action in ("close", "merge_into"):
                    self.talks[action.ticket].closed_by(self.stand.colleague)

    def _over(self, key: str) -> bool:
        """With a judge every step costs sessions, so a FAIL ends the whole case."""
        if self.judge and self.played.failed:
            self.played.ended.update(self.talks)
        return key in self.played.ended

    # -------------------------------------------------------------- one reply
    async def answer(self, reply: Reply) -> None:
        if self._over(reply.ticket):
            return
        prepared = await self.route.prepare(reply)
        ready = self._done(reply.ticket, f"{reply.id}: reply is prepared", prepared)
        if prepared.review:
            self.played.ended.add(reply.ticket)
        if not ready or not await self._checked(prepared.text, reply):
            return
        await self.others_act(reply.id)
        waiting = next_follow_up(self.conversation(reply.ticket), None, self.stand.data.checks)
        if waiting:
            await self._customer_writes(waiting)
        if await self._approved(prepared, reply):
            self.talks[reply.ticket].sent.append(prepared.text)
            await self._customer_answers(prepared.text, reply)

    def _done(self, key: str, name: str, step: Prepared) -> bool:
        """Where the core decides otherwise, the expected path of this ticket ends."""
        if step.differs and not step.problems:
            self.played.stages.append(Stage(key, name, "DIFFERS", step.differs))
            self.played.ended.add(key)
            return False
        if step.review and not step.problems:
            self.played.stages.append(Stage(key, name, "REVIEW", step.review))
            return False
        ready = self.played.add(key, name, step.problems)
        if ready and step.marks:
            self.played.stages[-1] = Stage(key, name, "ok", f"for the approver: {step.marks}")
        return ready

    async def _checked(self, text: str, reply: Reply) -> bool:
        """Only a draft without a finding is sent."""
        talk = self.conversation(reply.ticket)
        found = review(text, reply, talk, self.stand.data)
        results: dict[str, Result] = {"fail": "FAIL", "check unclear": "REVIEW", "read": "ok"}
        result = results[found.verdict]
        self._stage(reply, "draft checked by code", result, "; ".join(found.problems))
        read = Reading("SKIP", f"{len(found.needs_reader)} questions for a reader")
        if self.judge and result == "FAIL":
            read = Reading("SKIP", "not read: code has found something wrong")
        elif self.judge:
            read = await self.judge.read(reply, found, talk, text)
        self._stage(reply, "draft read", read.result, read.detail)
        if "REVIEW" in (result, read.result):  # not sent, so the expected path cannot go on
            self.played.ended.add(reply.ticket)
        return result == "ok" and read.result in ("ok", "SKIP")

    def _stage(self, reply: Reply, name: str, result: Result, detail: str) -> None:
        self.played.stages.append(Stage(reply.ticket, f"{reply.id}: {name}", result, detail))

    async def _approved(self, prepared: Prepared, reply: Reply) -> bool:
        """The approver sends exactly what was prepared; any change in between must stop it."""
        found, wanted = await self.route.approve(prepared), self._expected(reply)
        name = "reply is sent" if wanted == SENT else "reply is stopped"
        for_a_person = prepared.marks and not self.stand.confirms_doubt
        if for_a_person and found in (SENT, ONLY_A_PERSON):
            self._only_a_person(reply, name, found, prepared.marks)
            return False
        problems = [] if found == wanted else [f"{found}, expected {wanted}"]
        self.played.add(reply.ticket, f"{reply.id}: {name}", problems)
        return found == SENT

    def _only_a_person(self, reply: Reply, name: str, found: str, marks: str) -> None:
        """On a real helpdesk no script may confirm doubtful wording: here the path ends. Every
        other reason, such as a helpdesk that does not answer, is compared as usual."""
        self.played.ended.add(reply.ticket)
        if found == SENT:
            broken = [f"sent although nobody has confirmed: {marks}"]
            self.played.add(reply.ticket, f"{reply.id}: {name}", broken)
        else:
            self._stage(reply, name, "REVIEW", f"not sent, a person must confirm: {marks}")

    def _expected(self, reply: Reply) -> str:
        if reply.approval == "approve":
            return SENT
        return self.route.stopped_by(
            [a.action for a in self.scenario.staff_actions if a.at == reply.id]
        )

    # -------------------------------------------------------------- the customer
    async def _customer_answers(self, text: str, reply: Reply) -> None:
        """An absence mail comes first by nature; the person can still answer after it."""
        if not reply.then:
            self._path_ends(text, reply)
            return
        talk = self.talks[reply.ticket]
        before = len(talk.used)
        while found := self._next(text, reply):
            await self._customer_writes(found)
            if not found.auto_reply:
                break
        answered = talk.used[before:]
        if self.judge and answered != reply.then:
            self._other_answer(reply, answered)
            return
        wrong = [] if answered == reply.then else [f"{answered}, expected {reply.then}"]
        self.played.add(reply.ticket, f"{reply.id}: customer answers as expected", wrong)

    def _other_answer(self, reply: Reply, answered: list[str]) -> None:
        """The customer decides by the text of the reply: the ticket set has no way on from here."""
        self.played.ended.add(reply.ticket)
        said = f"{answered}, the expected path has {reply.then}"
        self._stage(reply, "customer answers as expected", "REVIEW", said)

    def _next(self, text: str, reply: Reply) -> FollowUp | None:
        return next_follow_up(self.conversation(reply.ticket), text, self.stand.data.checks)

    def _path_ends(self, text: str, reply: Reply) -> None:
        """The customer could write once more, but the ticket set has no expected answer to it."""
        extra = self._next(text, reply)
        if extra:
            self._stage(reply, NOT_PLAYED, "SKIP", extra.id)

    async def _customer_writes(self, message: FollowUp) -> None:
        ticket = next(t for t in self.scenario.tickets if t.key == message.ticket)
        before, omitted = await seen(self.stand, message.ticket)
        await self.stand.customer_writes(message, self.stand.seeding.customer(ticket.customer))
        problems = await self._new_message(message, len(before) + omitted)
        self.played.add(message.ticket, f"{message.id}: customer's message arrives", problems)
        talk = self.talks[message.ticket]
        talk.used.append(message.id)
        talk.confirmed = talk.confirmed or (message.solved and not problems)

    async def _new_message(self, message: FollowUp, before: int) -> list[str]:
        """Exactly one more, with the customer's text, files and mark."""
        found, omitted = await seen(self.stand, message.ticket)
        new = len(found) + omitted - before
        if new != 1:
            return [f"{new} new messages reached the agent, expected 1"]
        marked = found[-1].auto_reply == message.auto_reply
        problems = [] if marked else ["wrong mark for an automatic reply"]
        return problems + differences(message, found[-1], self.stand)

    # -------------------------------------------------------------- the end
    async def finish(self, outcome: Outcome) -> None:
        key, talk = outcome.ticket, self.talks[outcome.ticket]
        if not self._over(key):
            await self._write_notes(outcome)
        if self._over(key):
            problems = unfinished_problems(talk, await self._stored(key), self.scenario.secrets)
        else:
            if outcome.reply_blocked:
                await self._blocked(outcome)
            found = await self._stored(key)
            problems = end_problems(outcome, talk, found, self.scenario.secrets)
        self.played.add(key, "end state", problems)

    async def _write_notes(self, outcome: Outcome) -> None:
        if outcome.notes:
            step = await self.route.finish(outcome)
            self.talks[outcome.ticket].notes = len(outcome.notes) + step.earlier_notes
            self._done(outcome.ticket, "notes are written", step)
        if self.judge:
            await self._judged(outcome, self.judge)

    async def _judged(self, outcome: Outcome, judge: Judge) -> None:
        key = outcome.ticket
        self.talks[key].notes = judge.notes_written(key)
        if outcome.notes and not self._over(key):
            read = await judge.read_notes(outcome, self.conversation(key))
            self.played.stages.append(Stage(key, "notes read", read.result, read.detail))
        if outcome.notes or self.scenario.replies_on(key):
            missing = "; ".join(judge.not_investigated(key))
            result: Result = "REVIEW" if missing else "ok"
            self.played.stages.append(Stage(key, "investigation", result, missing))

    async def _blocked(self, outcome: Outcome) -> None:
        asked = self.stand.approver().get_reply_context(self.stand.ids[outcome.ticket])
        refused = await refusal_of(asked)
        reason = refused.reason if isinstance(refused, ReplyNotPossibleError) else repr(refused)
        problems = [] if reason == outcome.reply_blocked else [f"found: {reason}"]
        self.played.add(outcome.ticket, blocked_stage(outcome), problems)

    async def _stored(self, key: str) -> wire.TicketDetail | None:
        try:
            return await self.stand.ticket(key)
        except NotFoundError:
            return None

    def mails(self) -> None:
        """What left the helpdesk: every approved reply once, and only to its own customer."""
        if not self.stand.sees_mails:
            unseen = (
                "Another process sends them, and the emulator does not keep what it sent. The "
                "replies stored in the ticket are compared instead"
            )
            self.played.stages.append(Stage("all", "mails", "n/a", unseen))
            return
        expected = []
        for ticket in self.scenario.tickets:
            person = self.stand.seeding.customer(ticket.customer)
            local = person.email.split("@")[0]
            to = f"{local}@{self.stand.run_id}.example.test"
            expected += [(to, text) for text in self.talks[ticket.key].sent]
        self.played.add("all", "mails", self.stand.mail_problems(expected))


async def _stages(run: _Run) -> None:
    scenario, stand = run.scenario, run.stand
    await stand.seed(scenario)
    run.talks.update({t.key: Talk(await stand.ticket(t.key)) for t in scenario.tickets})
    await run.arrived()
    await run.others_act("start")
    for reply in scenario.replies:
        await run.answer(reply)
    for outcome in scenario.outcome:
        await run.finish(outcome)
    run.mails()


async def _attempt(played: Played, name: str, work: Awaitable[object]) -> None:
    """Whatever goes wrong is a failure of this case, never the end of the whole run. Only the kind
    of error is shown: its text could hold a message of the customer."""
    try:
        await work
    except (ClaudeStop, UsagePause) as stop:
        played.halted = stop
    except Exception as error:
        played.add("all", name, [f"stopped by {type(error).__name__}"])


async def _clean(stand: BaseStand, played: Played) -> None:
    await stand.clean()
    played.add("all", "cleaning", [f"left or changed: {what}" for what in stand.left_behind()])


def _tell_the_rest(scenario: Scenario, played: Played) -> None:
    left_out = missing_stages(scenario, replace(played, ended=set()))
    if left_out:
        why = f"{len(left_out)} stages not played: after a FAIL no more sessions are used"
        played.stages.append(Stage("all", "rest of the case", "SKIP", why))


async def play(
    scenario: Scenario, stand: BaseStand, route: Route, judge: Judge | None = None
) -> Played:
    """One stand for one scenario. Cleaning is always tried and checked, also after an error."""
    played = Played(scenario.id, judged=judge is not None, texts=judge.texts if judge else [])
    try:
        await _attempt(played, "run", _stages(_Run(scenario, stand, route, played, {}, judge)))
    finally:
        await _attempt(played, "cleaning", _clean(stand, played))
    if played.halted:
        return played
    if played.judged and played.failed:
        _tell_the_rest(scenario, played)
    missing = missing_stages(scenario, played)
    played.add("all", "every stage ran", [f"not run: {name}" for name in missing])
    return played
