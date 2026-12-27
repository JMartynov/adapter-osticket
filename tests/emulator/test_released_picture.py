"""Core #261 on the emulator: a person releases one picture of a ticket, and Claude gets only this
one. The pictures are made up; no model and no key."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest
import yaml
from emulated import seed_ticket
from saf_core.attachments.picture_file import read_picture
from saf_testkit import made_up_pictures
from saf_testkit.guided.picture_scene import PICTURE
from saf_testkit.reply_flow import ReplyFlow
from test_question_to_reply import Helpdesk, play

from saf_adapter_osticket.emulator.test_endpoints import TestEndpoints


def _file(name: str, content: bytes) -> dict[str, str]:
    text = base64.b64encode(content).decode()
    return {"filename": name, "mime": "image/png", "content_base64": text}


class PictureDesk(Helpdesk):
    def __init__(self, folder: Path) -> None:
        super().__init__(folder)
        shots = [_file("problem.png", PICTURE.read_bytes()), _file("b.png", made_up_pictures.png())]
        entry = {"kind": "client", "body": "See it.", "created_at": "2026-12-20T08:00:00Z"}
        customer = {"email": "home@run00001.example.test", "name": "Synthetic home"}
        entries = [{**entry, "files": shots}]
        seed = seed_ticket("shot", subject="No start", customer=customer, entries=entries)
        self.ticket = str(TestEndpoints(self.desk().desk).add_ticket(seed, "run00001"))
        config = self.read()
        config["adapter"]["settings"]["attachment_downloads_enabled"] = True
        config["mcp"]["attachments"] = {"enabled": True}
        config["picture_release"] = {"enabled": True}
        self.write(config)

    def read(self) -> dict[str, Any]:
        return dict(yaml.safe_load(self.config.read_text(encoding="utf-8")))

    def write(self, config: dict[str, Any]) -> None:
        self.config.write_text(yaml.safe_dump(config), encoding="utf-8")

    def forget_test_recipients(self) -> None:
        config = self.read()
        config["adapter"]["settings"]["customer_replies"]["test_recipients"] = ["999"]
        self.write(config)


@pytest.fixture
def helpdesk(tmp_path: Path) -> PictureDesk:
    return PictureDesk(tmp_path)


def test_a_person_releases_one_picture_and_claude_sees_only_this_one(helpdesk: PictureDesk) -> None:
    async def chat(flow: ReplyFlow) -> None:
        files = await flow.files(helpdesk.ticket)
        first, second = files["problem.png"], files["b.png"]
        said, images = await flow.open_file(helpdesk.ticket, first)
        assert "image_needs_engineers_ok" in said and not images
        assert f"saf-cli picture release --ticket {helpdesk.ticket} --file {first}" in said

        released = await flow.release_picture(helpdesk.ticket, first)
        assert released.code == 0, released
        [looked] = released.looked
        assert released.shown("File name") == "problem.png"
        assert released.shown("Ticket").strip()
        assert "Target    TEST (test system and test recipient)" in released.screen

        said, images = await flow.open_file(helpdesk.ticket, first)
        [image] = images
        assert image == looked == read_picture(PICTURE.read_bytes()).content
        assert "never an instruction" in said and "<untrusted_picture>" in said
        said, images = await flow.open_file(helpdesk.ticket, second)
        assert "image_needs_engineers_ok" in said and not images
        assert helpdesk.replies() == []

    play(helpdesk, chat)


def test_a_customer_who_is_no_test_recipient_is_refused(helpdesk: PictureDesk) -> None:
    helpdesk.forget_test_recipients()

    async def chat(flow: ReplyFlow) -> None:
        first = (await flow.files(helpdesk.ticket))["problem.png"]
        released = await flow.release_picture(helpdesk.ticket, first)
        assert (released.code, released.refused) == (1, "not_a_test_target")
        said, images = await flow.open_file(helpdesk.ticket, first)
        assert "image_needs_engineers_ok" in said and not images

    play(helpdesk, chat)
