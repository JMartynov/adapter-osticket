"""Find a ticket, open it, prepare the reply, a person approves, it is sent, and the
status is told. On the emulator, scripted, with made-up tickets; no model and no key."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from emulated import seed_ticket
from saf_mcp_server.auth import McpConfigError
from saf_testkit.reply_flow import ReplyFlow

from saf_adapter_osticket.config import ACTION_KEY_ENV, EmulatorSettings
from saf_adapter_osticket.emulator import requests
from saf_adapter_osticket.emulator.model import now, stamp
from saf_adapter_osticket.emulator.server import BridgeEmulator
from saf_adapter_osticket.emulator.test_endpoints import TestEndpoints
from saf_adapter_osticket.emulator.text import column
from saf_adapter_osticket.mapper import INCOMPLETE

TEXT = "Hello,\n\nplease check host, port and firewall settings.\n\nBest regards"
GUESS = "FAKE a guess"
KEYWORDS = {
    "connection": ["cannot connect"],
    "billing_refund": ["refund"],
    "licensing_transfer": ["transfer licen[cs]e"],
    "access_reset": ["reset (?:my )?password"],
    "gdpr_delete": ["delete my data"],
}
SWITCH = {"tenants": {"demo": {"ai_enabled": True, "customer_replies_enabled": True}}}


class Helpdesk:
    """An installation in a folder: the emulator's file and the settings of both sides."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.config = folder, folder / "saf.yaml"
        self.settings = {
            "data_db": (folder / "osticket.sqlite").as_posix(),
            "customer_replies": True,
            "hold_field": True,
        }
        self.office = self.add("office", "I cannot connect to the server from the office.")
        self.home = self.add("home", "I cannot connect to the server from home.")
        self._article("Cannot connect", "Check host, port and firewall settings.")
        self._configure()

    def _configure(self) -> None:
        policy = {"topics": {"connection": {"risk": "LOW"}}, "topic_keywords": KEYWORDS}
        files = {"policy.yaml": policy, "switch.yaml": SWITCH}
        for name, content in files.items():
            (self.folder / name).write_text(yaml.safe_dump(content), encoding="utf-8")
        adapter = {
            "mode": "emulator",
            "emulator": self.settings,
            "customer_replies": {"test_recipients": ["1", "2"]},
        }
        config = {
            "adapter": {"plugin": "osticket", "settings": adapter},
            "core": {"policy_files": ["policy.yaml"], "kill_switch_file": "switch.yaml"},
            "mcp": {
                "tenant_id": "demo",
                "acl_scopes": ["support", "all"],
                "ticket_search": {"enabled": True},
            },
            "customer_replies": {"enabled": True},
        }
        self.config.write_text(yaml.safe_dump(config), encoding="utf-8")

    def desk(self) -> BridgeEmulator:
        return BridgeEmulator(EmulatorSettings.model_validate(self.settings))

    def add(self, key: str, body: str) -> str:
        customer = {"email": f"{key}@run00001.example.test", "name": f"Synthetic {key}"}
        entries = [{"kind": "client", "body": body, "created_at": "2026-12-20T08:00:00Z"}]
        seed = seed_ticket(
            key, subject=f"No connection from {key}", customer=customer, entries=entries
        )
        return str(TestEndpoints(self.desk().desk).add_ticket(seed, "run00001"))

    def _article(self, question: str, answer: str) -> None:
        seed = {"key": "connect", "question": question, "answer": answer, "visibility": "public"}
        article = requests.SeedArticle.model_validate({**seed, "updated_at": stamp(now())})
        row = {**article.model_dump(), "category_id": 1, "run_id": None}
        self.desk().desk.store.add("faq", row)

    def renumber(self, ticket_id: str, number: str) -> None:
        store = self.desk().desk.store
        store.rows["ticket"][int(ticket_id)]["number"] = number
        store.save("ticket", int(ticket_id))

    def customer_writes(self, ticket_id: str, text: str) -> None:
        desk = self.desk().desk
        ticket = desk.store.rows["ticket"][int(ticket_id)]
        desk.customer_message(ticket, text, ticket["user_id"])

    def replies(self) -> list[tuple[str, str]]:
        """Ticket id and text of everything that support sent to a customer."""
        rows = self.desk().desk.store.rows["entry"].values()
        return [(str(r["ticket_id"]), r["value"]) for r in rows if r["kind"] == "staff"]


@pytest.fixture
def helpdesk(tmp_path: Path) -> Helpdesk:
    return Helpdesk(tmp_path)


Chat = Callable[[ReplyFlow], Awaitable[None]]


def play(helpdesk: Helpdesk, chat: Chat) -> None:
    async def run() -> None:
        async with ReplyFlow.started(helpdesk.config) as flow:
            assert (await flow.register()).code == 0
            await chat(flow)

    asyncio.run(run())


def test_from_the_question_to_the_status(helpdesk: Helpdesk) -> None:
    """Two tickets fit the question; the reply goes to the one that was opened."""

    async def chat(flow: ReplyFlow) -> None:
        assert not [name for name in await flow.tools() if "send" in name or "approve" in name]
        found = await flow.found(text="cannot connect")
        assert set(found) == {helpdesk.office, helpdesk.home}
        opened = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        assert opened["number"] == found[helpdesk.home]["number"]
        known = await flow.ask("search_knowledge", query="cannot connect firewall")
        assert [article["kb_id"] for article in known["results"]] == ["faq_1"]
        prepared = await flow.prepare(opened, TEXT, cited_kb_ids=["faq_1"])
        assert prepared["status"] == "PREPARED", prepared
        assert await flow.status(helpdesk.home) == [("PREPARED", None)]
        assert helpdesk.replies() == []

        approved = await flow.approve(prepared["reply"]["reply_id"])
        assert approved.shown("Ticket") == opened["number"] != helpdesk.home
        assert approved.shown("Ticket id") == helpdesk.home
        assert approved.shown("Topic") == "No connection from home"
        assert "<home@run00001.example.test>" in approved.shown("To")
        assert approved.shown("Target").startswith("TEST")
        assert (approved.code, helpdesk.replies()) == (0, [(helpdesk.home, TEXT)])
        assert await flow.status(helpdesk.home) == [("SENT", None)]
        again = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        assert [entry["kind"] for entry in again["entries"]] == ["client", "staff"]
        assert await flow.status(helpdesk.office) == []

    play(helpdesk, chat)


def test_the_model_sees_that_an_article_was_cut(helpdesk: Helpdesk) -> None:
    helpdesk._article("Printer manual", column("<p>Install the printer.</p>" + "word " * 20_000))

    async def chat(flow: ReplyFlow) -> None:
        known = await flow.ask("search_knowledge", query="install printer")
        texts = {article["kb_id"]: article["text"] for article in known["results"]}
        shown = texts["faq_2"]
        assert INCOMPLETE in shown and "Install the printer." in shown and len(shown) < 1500

    play(helpdesk, chat)


def test_another_ticket_opened_in_between(helpdesk: Helpdesk) -> None:
    async def chat(flow: ReplyFlow) -> None:
        home = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        office = await flow.ask("read_ticket:messages", ticket_id=helpdesk.office)
        mixed = home | {"correlation_id": office["correlation_id"]}
        assert (await flow.prepare(mixed, TEXT))["status"] == "STALE_CONTEXT"
        copied = f"Hello,\n\nabout your ticket {office['number']}: please check the port."
        refused = await flow.prepare(home, copied)
        assert (refused["status"], refused["reasons"]) == ("REJECTED", ["text_from_another_ticket"])
        prepared = await flow.prepare(home, TEXT)
        approved = await flow.approve(prepared["reply"]["reply_id"])
        assert approved.shown("Ticket") == home["number"]
        assert helpdesk.replies() == [(helpdesk.home, TEXT)]

    play(helpdesk, chat)


def test_the_number_of_one_ticket_is_the_id_of_another(helpdesk: Helpdesk) -> None:
    """The engineer means the visible number, so search shows only the ticket with this number. If
    the other one is opened by its id all the same, the approver sees its number."""
    helpdesk.renumber(helpdesk.office, helpdesk.home)

    async def chat(flow: ReplyFlow) -> None:
        found = await flow.found(text=helpdesk.home)
        numbers = {ticket_id: ticket["number"] for ticket_id, ticket in found.items()}
        assert numbers == {helpdesk.office: helpdesk.home}
        wrong = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        assert wrong["number"] == "100014"
        prepared = await flow.prepare(wrong, TEXT)
        stopped = await flow.approve(prepared["reply"]["reply_id"], passphrase="")
        assert stopped.shown("Ticket") == "100014"
        assert (stopped.refused, helpdesk.replies()) == ("not_approved", [])

    play(helpdesk, chat)


def test_what_claude_can_tell_when_nothing_was_sent(helpdesk: Helpdesk) -> None:
    async def chat(flow: ReplyFlow) -> None:
        async def waiting(ticket_id: str) -> str:
            opened = await flow.ask("read_ticket:messages", ticket_id=ticket_id)
            return str((await flow.prepare(opened, TEXT))["reply"]["reply_id"])

        reply_id = await waiting(helpdesk.home)
        await flow.command("reject", "--reply-id", reply_id, "--reason", "wrong_answer")
        assert await flow.status(helpdesk.home) == [("CANCELLED", "rejected:wrong_answer")]

        reply_id = await waiting(helpdesk.office)
        helpdesk.customer_writes(helpdesk.office, "It works again, thank you.")
        assert "conversation_changed" in (await flow.approve(reply_id)).refused
        ((state, reason),) = await flow.status(helpdesk.office)
        assert state == "CANCELLED" and "changed" in str(reason)
        assert helpdesk.replies() == []

    play(helpdesk, chat)


def test_a_model_with_a_terminal_does_not_get_past_the_approval(helpdesk: Helpdesk) -> None:
    """It knows the reply and the command, but not the passphrase of the registered person."""

    async def chat(flow: ReplyFlow) -> None:
        opened = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        reply_id = (await flow.prepare(opened, TEXT))["reply"]["reply_id"]
        attempts = [
            (await flow.approve(reply_id, terminal=False), "needs_an_interactive_terminal"),
            (await flow.approve(reply_id, passphrase=GUESS), "approver_not_authenticated"),
            (await flow.command("register", "--approver", "staff_2"), "existing_approver_needed"),
            (await flow.command("test-approve", "--reply-id", reply_id), "scripted_approver_off"),
        ]
        assert [(a.code, a.refused) for a, _ in attempts] == [(1, why) for _, why in attempts]
        assert helpdesk.replies() == []
        assert await flow.status(helpdesk.home) == [("PREPARED", None)]

    play(helpdesk, chat)


def test_without_the_action_key_even_the_right_passphrase_sends_nothing(
    helpdesk: Helpdesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model's terminal: the key is only in the approver's."""
    whole = BridgeEmulator.http

    def without(self: BridgeEmulator, key: str = "reading", *, owned: bool = False) -> Any:
        return None if key == "action" else whole(self, key, owned=owned)

    monkeypatch.setattr(BridgeEmulator, "http", without)

    async def chat(flow: ReplyFlow) -> None:
        opened = await flow.ask("read_ticket:messages", ticket_id=helpdesk.home)
        reply_id = (await flow.prepare(opened, TEXT))["reply"]["reply_id"]
        assert (await flow.approve(reply_id)).code != 0
        assert helpdesk.replies() == []
        assert await flow.status(helpdesk.home) == [("PREPARED", "AuthError")]

    play(helpdesk, chat)


def test_the_server_does_not_start_with_the_action_key(
    helpdesk: Helpdesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ACTION_KEY_ENV, "FAKE_action_key")
    with pytest.raises(McpConfigError, match=ACTION_KEY_ENV) as refused:
        play(helpdesk, lambda _: pytest.fail("the server started"))
    assert "FAKE_action_key" not in str(refused.value)
