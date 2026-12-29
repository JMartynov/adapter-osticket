"""The guided demo, without Docker and without Claude (docs/live-demo.md)."""

from __future__ import annotations

import base64
import re
import sys
from pathlib import Path

import pytest
from saf_testkit.guided.coverage import shown_twice, without_a_scene
from saf_testkit.guided.desk import Happens, Mail, Say
from saf_testkit.guided.picture_scene import PICTURE, PICTURE_NAME

from live_demo import server
from live_demo import sets as ticket_sets
from live_demo.desk import OsTicketDesk
from live_demo.scenes import MESSAGES, OPEN, PHONE_CALL, SCENES
from ticket_set.loader import load

DATA = {s.id: s for s in load().scenarios}


def test_the_demo_shows_every_tool_and_workflow() -> None:
    """New in the product? Then it needs a scene here (skill dev-ticket-runner)."""
    assert without_a_scene(SCENES) == []


def test_the_tour_is_short_and_shows_each_feature_once() -> None:
    assert shown_twice(SCENES) == []
    assert len(SCENES) <= 13  # more people give up in a longer demo


def test_the_rules_that_need_a_new_real_run_are_the_ones_of_the_demo() -> None:
    """``--checked`` compares them; it must not start Docker for that."""
    (rules,) = OsTicketDesk().steering()
    assert "topic_keywords" in rules.read_text(encoding="utf-8")


def test_the_demo_starts_with_the_three_ways_after_a_triage() -> None:
    assert [scene.id for scene in SCENES[:3]] == ["solve", "corrected", "triage"]


def test_the_question_on_the_phone_shares_no_important_word_with_its_article() -> None:
    article = next(a for a in load().articles if a.id == "it_camera_black")
    said = set(re.findall(r"\w{4,}", PHONE_CALL.lower()))
    assert not said & set(re.findall(r"\w{4,}", f"{article.question} {article.answer}".lower()))
    assert "slider" in article.answer


def test_every_message_of_a_scene_exists_and_is_not_a_held_out_case() -> None:
    sent = {step.name for scene in SCENES for step in scene.steps if isinstance(step, Mail)}
    assert sent == set(MESSAGES)
    for source in [*OPEN.values(), *MESSAGES.values()]:
        scenario = DATA[source.scenario]
        assert not scenario.held_out
        assert len(scenario.tickets) > source.number
        if source.follow_up:
            assert source.ticket in MESSAGES
            assert source.follow_up in {f.id for f in scenario.follow_ups}


def test_the_customer_of_the_picture_scene_sends_the_made_up_screenshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk, opened = OsTicketDesk(), []
    monkeypatch.setattr(desk, "_free", lambda name: name)
    monkeypatch.setattr(desk, "_open", lambda *given, files: opened.append((*given, files)))
    desk.send("picture")
    desk.send("vpn")
    (_, written, [file]), (_, _, none) = opened
    assert written.subject == "The program does not save" and none == []
    assert file["filename"] == PICTURE_NAME
    assert base64.b64decode(file["content_base64"]) == PICTURE.read_bytes()
    assert "EX-4417" not in written.body  # only the picture says it


def test_a_scene_names_only_tickets_that_are_there_by_then() -> None:
    there = set(OPEN)
    for scene in SCENES:
        for step in scene.steps:
            if isinstance(step, Mail):
                there.add(step.name)
            elif isinstance(step, Say):
                named = set(re.findall(r"\{(\w+)\.\w+\}", step.text + step.look_for))
                assert named <= there, scene.id
        assert {*scene.notes, *scene.no_reply} <= there


def test_the_server_does_not_start_without_a_demo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(server, "STATE", tmp_path)
    assert server.main() == 2
    assert "not running" in capsys.readouterr().err


def test_the_starter_needs_only_the_standard_library() -> None:
    text = (Path(__file__).parents[2] / "start_demo.py").read_text(encoding="utf-8")
    used = set(re.findall(r"(?m)^(?:import|from) (\w+)", text)) - {"__future__"}
    assert used <= sys.stdlib_module_names


def test_every_ticket_of_the_set_can_be_chosen_except_the_held_out_ones() -> None:
    found = ticket_sets.sets(load())
    shown = {case.id for one in found for case in one.cases}
    assert shown == {s.id for s in DATA.values() if not s.held_out}
    assert all(one.cases for one in found)


def test_every_message_that_a_set_names_can_be_sent() -> None:
    known = ticket_sets.sources(load())
    for case in (case for one in ticket_sets.sets(load()) for case in one.cases):
        later = [step.name for step in case.meanwhile if isinstance(step, Mail)]
        assert {*case.tickets, case.main, *filter(None, [case.answer]), *later} <= set(known)
        assert case.main in case.tickets
        assert case.expect


def test_what_a_colleague_does_meanwhile_is_part_of_the_scene() -> None:
    cases = {case.id: case for one in ticket_sets.sets(load()) for case in one.cases}
    (gone,) = cases["fac_ticket_disappears"].meanwhile
    assert isinstance(gone, Happens)
    assert gone.event == "staff_delete"
    assert cases["bill_question_changes_while_drafting"].meanwhile
    assert not cases["bill_question_changes_while_drafting"].answer
