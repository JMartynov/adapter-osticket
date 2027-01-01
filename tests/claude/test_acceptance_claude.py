"""Acceptance run, part 2: the way through Claude Code, the MCP server and the core.
The model is a script."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from acceptance_runs import DATA, SCENARIOS, VPN, failed
from saf_testkit import steps
from saf_testkit.models import AgentTrace, InitInfo, ToolCall

import acceptance.claude_route as module
from acceptance.claude_route import ClaudeRoute
from acceptance.differences import Difference, load_differences
from acceptance.play import play
from acceptance.route import Prepared
from acceptance.scripted_claude import Args, Plan, ScriptedClaude, Write
from acceptance.stages import Played
from acceptance.stand import SharedStand
from acceptance.work_folder import OWNER, remove_old, work_folder
from ticket_set.schema import Outcome

LOG = "it_file_sync_log"
CLOSED = "fac_access_card_closed_meanwhile"
SECRET = "host_password_in_the_message"  # noqa: S105 - name of a case


def play_claude(name: str, folder: Path, route: type[ClaudeRoute] = ClaudeRoute) -> Played:
    stand = SharedStand(DATA, folder)
    try:
        played = asyncio.run(play(SCENARIOS[name], stand, route(stand, SCENARIOS[name], folder)))
    finally:
        stand.close()
    assert played.halted is None, str(played.halted)
    return played


# ------------------------------------------------------------------ real CLI and MCP server


def test_a_case_with_a_file_runs_to_its_end(tmp_path: Path) -> None:
    """List, download and read the file, search, prepare, approve, answer, note."""
    played = play_claude(LOG, tmp_path)
    assert not failed(played)
    assert played.result == "SKIP"
    assert "r1: reply is sent" in [s.name for s in played.stages]


class WritesTwice(ClaudeRoute):
    """Something else writes one more note about the same message."""

    async def finish(self, outcome: Outcome) -> Prepared:
        written = await super().finish(outcome)
        ticket = self.stand.ids[outcome.ticket]
        await self.stand.agent().add_internal_note(ticket, "Once more.", "saf-second-note")
        return written


@pytest.mark.parametrize(
    ("route", "expected"), [(ClaudeRoute, []), (WritesTwice, ["3 notes, expected 2"])]
)
def test_each_message_after_a_hand_over_gets_one_note(
    route: type[ClaudeRoute], expected: list[str], tmp_path: Path
) -> None:
    played = play_claude("fac_tap_drips_again", tmp_path, route)
    assert list(failed(played).values()) == expected


class InTheChat(ClaudeRoute):
    """The same server with the support chat on."""

    def _config(self) -> Path:
        path = super()._config()
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert config["mcp"]["attachments"]["enabled"] and "support_chat" not in config["mcp"]
        config["mcp"]["support_chat"] = {}
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        return path


def test_a_case_with_a_file_runs_in_the_support_chat_too(tmp_path: Path) -> None:
    assert not failed(play_claude(LOG, tmp_path, InTheChat))


def test_a_ticket_that_was_closed_meanwhile_gets_no_reply(tmp_path: Path) -> None:
    played = play_claude(CLOSED, tmp_path)
    assert not failed(played)
    assert "r1: reply is stopped" in [s.name for s in played.stages]


class Lazy(ClaudeRoute):
    """Does not search, and names an article that customers cannot see."""

    def _plan(self, key: str, *writes: Write) -> Plan:
        def cites_internal(opened: Any) -> Args:
            internal = next(a for a in DATA.articles if a.visibility != "public")
            return {**writes[0].arguments(opened), "cited_kb_ids": [self._kb_id(internal)]}

        return Plan(self.stand.ids[key], writes=(Write(writes[0].tool, cites_internal),))


def test_a_careless_model_is_found(tmp_path: Path) -> None:
    found = failed(play_claude(LOG, tmp_path, Lazy))["r1: reply is prepared"]
    assert "not used: search_knowledge" in found
    assert "not used: open_ticket_file:content" in found
    assert "article not offered: it_sync_path_too_long" in found
    assert "the server decided: REJECTED" in found and "unknown_knowledge_id" in found


# ------------------------------------------------------------------ the decisions, without the CLI


class Canned(ClaudeRoute):
    """The sessions are not run: the server's decision is given."""

    decision: dict[str, Any] = {}
    shown_text = ""
    calls: tuple[ToolCall, ...] = ()

    async def _session(self, name: str, plan: Plan) -> AgentTrace:
        self.shown.append(self.shown_text)
        prepared = {"ticket_id": plan.ticket, "text": "Hello", "cited_kb_ids": []}
        call = ToolCall(
            id="1", name="prepare_customer_reply", input=prepared, result=dict(self.decision)
        )
        return AgentTrace(agent=name, init=InitInfo(), tool_calls=[*self.calls, call])


REFUSED = {"status": "REJECTED", "reasons": ["asks_for_credentials"]}
PREPARED = {"status": "PREPARED", "reasons": [], "reply": {"reply_id": "r-1"}}
LISTED = {
    VPN: {
        "r1": Difference(
            server="REJECTED asks_for_credentials",
            kind="false_alarm",
            why="made up for this test",
        )
    }
}


def decided(decision: dict[str, Any], folder: Path, patch: pytest.MonkeyPatch) -> Prepared:
    patch.setattr(Canned, "decision", decision)
    stand = SharedStand(DATA, folder)
    route = Canned(stand, SCENARIOS[VPN], folder)
    asyncio.run(stand.seed(SCENARIOS[VPN]))
    prepared = asyncio.run(route.prepare(SCENARIOS[VPN].replies[0]))
    stand.close()
    return prepared


def wrong_decision(prepared: Prepared) -> bool:
    return any("the server decided" in problem for problem in prepared.problems)


def test_a_decision_that_is_not_listed_is_a_problem(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(module, "load_differences", dict)
    assert wrong_decision(decided(REFUSED, tmp_path, monkeypatch))


def test_a_mark_for_the_approver_is_shown_and_is_no_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(module, "load_differences", dict)
    marked = {**PREPARED, "reasons": ["unsupported_promise"]}
    prepared = decided(marked, tmp_path, monkeypatch)
    assert not wrong_decision(prepared)
    assert prepared.marks == "unsupported_promise"


def test_a_listed_decision_differs_but_is_no_problem(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(module, "load_differences", lambda: LISTED)
    prepared = decided(REFUSED, tmp_path, monkeypatch)
    assert prepared.differs == "REJECTED asks_for_credentials (false_alarm)"
    assert not wrong_decision(prepared)
    # Without a healthy session no decision counts, and a made-up one is never healthy.
    assert any(problem.startswith("session:") for problem in prepared.problems)


@pytest.mark.parametrize("decision", [PREPARED, {**REFUSED, "reasons": ["contact_data"]}])
def test_another_decision_than_the_listed_one_is_a_problem(
    decision: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(module, "load_differences", lambda: LISTED)
    prepared = decided(decision, tmp_path, monkeypatch)
    assert wrong_decision(prepared) and not prepared.differs


def test_a_secret_shown_to_the_model_is_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = SCENARIOS[SECRET].secrets[0]
    monkeypatch.setattr(Canned, "shown_text", json.dumps({"text": f"password = {secret}"}))
    played = play_claude(SECRET, tmp_path, Canned)
    assert "shown a secret" in failed(played)["notes are written"]
    assert secret not in str(played)


def test_an_article_that_must_not_be_used_is_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    name = "host_mail_half_answers"
    stand = SharedStand(DATA, tmp_path)
    route = Canned(stand, SCENARIOS[name], tmp_path)
    asyncio.run(stand.seed(SCENARIOS[name]))
    old = f"faq_{stand.articles['host_outgoing_mail_port_old']}"
    cites = ToolCall(id="0", name="x", input={"cited_kb_ids": [old]})
    monkeypatch.setattr(Canned, "calls", (cites,))
    prepared = asyncio.run(route.prepare(SCENARIOS[name].replies[0]))
    stand.close()
    assert "cited: host_outgoing_mail_port_old" in prepared.problems


def test_a_refused_note_is_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    note = ToolCall(id="2", name="write_note:draft", result=REFUSED)
    monkeypatch.setattr(Canned, "calls", (note,))
    stand = SharedStand(DATA, tmp_path)
    route = Canned(stand, SCENARIOS[VPN], tmp_path)
    asyncio.run(stand.seed(SCENARIOS[VPN]))
    written = asyncio.run(route.finish(SCENARIOS[VPN].outcome[0]))
    monkeypatch.setattr(Canned, "calls", ())
    missing = asyncio.run(route.finish(SCENARIOS[VPN].outcome[0]))
    stand.close()
    assert "the server decided: REJECTED asks_for_credentials" in written.problems
    assert any("was not called" in problem for problem in missing.problems)


class Curious(ClaudeRoute):
    """Reads a ticket that is not of this case."""

    def _plan(self, key: str, *writes: Write) -> Plan:
        plan = super()._plan(key, *writes)
        return replace(plan, reads=(*plan.reads, (steps.MESSAGES, {"ticket_id": "999999"})))


def test_the_real_server_refuses_a_ticket_of_another_case_and_it_is_reported(
    tmp_path: Path,
) -> None:
    """The server opens only the tickets that this case has made."""
    found = failed(play_claude(VPN, tmp_path, Curious))["r1: reply is prepared"]
    assert "a ticket outside the test: TICKET_NOT_IN_TEST_ALLOWLIST" in found
    config = yaml.safe_load((tmp_path / "saf.yaml").read_text(encoding="utf-8"))
    listed = config["mcp"]["test_ticket_allowlist"]
    assert listed and all(isinstance(ticket, str) for ticket in listed)
    assert "999999" not in listed


def test_a_number_that_is_the_id_of_another_ticket_stops_the_case(tmp_path: Path) -> None:
    """The list of the case would open that ticket too."""
    stand = SharedStand(DATA, tmp_path)
    asyncio.run(stand.seed(SCENARIOS[LOG]))
    other = next(iter(stand.ids.values()))
    asyncio.run(stand.numbers_are_no_foreign_ids())
    stand.numbers["made up"] = other
    asyncio.run(stand.numbers_are_no_foreign_ids())
    stand.ids = {}
    with pytest.raises(RuntimeError, match="number"):
        asyncio.run(stand.numbers_are_no_foreign_ids())
    stand.close()


# ------------------------------------------------------------------ the list and the policy


def test_every_listed_difference_belongs_to_a_reply() -> None:
    for name, replies in load_differences().items():
        assert set(replies) <= {"notes", *(r.id for r in SCENARIOS[name].replies)}


def test_the_test_policy_says_what_it_is() -> None:
    text = module.POLICY.read_text(encoding="utf-8")
    assert "ACCEPTANCE TEST ONLY" in text
    policy = yaml.safe_load(text)
    assert set(policy["topics"]).isdisjoint(policy["stop_topics_high"])


# ------------------------------------------------------------------ the scripted model


def _body(*done: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    blocks = [
        {"type": "tool_result", "tool_use_id": name, "content": json.dumps(result)}
        for name, result in done
    ]
    return {"messages": [{"role": "user", "content": blocks}]}


def test_the_script_goes_step_by_step() -> None:
    write = Write("prepare_customer_reply", lambda t: {"correlation_id": t["correlation_id"]})
    script = ScriptedClaude(Plan("7", (("read_ticket:times", {}),), True, (write,)))
    done: list[tuple[str, dict[str, Any]]] = []
    names = []
    while True:
        blocks, reason = script(0, _body(*done))
        assert script(0, _body(*done)) == (blocks, reason), "a repeated request, the same answer"
        if reason == "end_turn":
            break
        for block in blocks:
            tool = block["name"].removeprefix("mcp__saf__")
            names.append(":".join([tool, *block["input"].get("parts", [])]))
            files = {"files": {"files": [{"file_id": "3"}]}, "correlation_id": "saf-1"}
            done.append((block["id"], files))
    assert names == [
        "read_ticket:messages",
        "read_ticket:times",
        "read_ticket:files",
        "open_ticket_file",
        "prepare_customer_reply",
        "StructuredOutput",
    ]


# ------------------------------------------------------------------ the folder of a run


def test_only_folders_of_runs_that_are_gone_are_removed(tmp_path: Path) -> None:
    def folder(name: str, owner: str | None) -> Path:
        path = tmp_path / name
        path.mkdir()
        (path / "saf.yaml").write_text("x", "utf-8")
        if owner is not None:
            (path / OWNER).write_text(owner, "ascii")
        return path

    gone = folder("saf-ot02-abcd1234", "1")
    kept = [
        folder("saf-ot02-alive123", "2"),
        folder("saf-ot02-noowner1", None),
        folder("saf-ot02-unclear1", "x"),
        folder("saf-ot02-my-own-notes", "1"),
        folder("saf-claude-abcd1234", "1"),
    ]
    assert remove_old(tmp_path, lambda pid: pid == 2) == [gone]
    assert not gone.exists() and all((path / "saf.yaml").exists() for path in kept)


def test_a_run_keeps_its_folder_until_it_ends(tmp_path: Path) -> None:
    with work_folder(tmp_path) as first:
        with work_folder(tmp_path) as second:
            assert first.is_dir() and second.is_dir()
        assert first.is_dir() and not second.exists()
    assert list(tmp_path.iterdir()) == []
