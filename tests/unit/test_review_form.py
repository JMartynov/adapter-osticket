"""The review form: blind, escaped, repeatable, without held-out cases."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ticket_set.loader import load
from ticket_set.review_form import main

DATA = load()
CASES = [scenario for scenario in DATA.scenarios if not scenario.held_out and scenario.replies]


def report(path: Path, status: str, text: str, number: str = CASES[0].id) -> Path:
    """The name of the file is the time of the run."""
    texts = [
        {"title": "t1 r1, prepare_customer_reply: REJECTED weakens_security", "body": "REFUSED"},
        {"title": "t1 r1, prepare_customer_reply: PREPARED", "body": text},
        {"title": "t1 r1, second reader", "body": "VERDICT"},
    ]
    run = {"number": number, "status": status, "texts": texts}
    content = {"backend": "test", "started_at": path.stem, "scenarios": [run]}
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def form(tmp_path: Path, *reports: Path) -> tuple[str, dict[str, Any]]:
    out = tmp_path / "out"
    assert main([*map(str, reports), "--out", str(out)]) == 0
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    return (out / "review-form.html").read_text(encoding="utf-8"), key


def test_the_form_is_blind_and_escaped(tmp_path: Path) -> None:
    text = "<script>alert(1)</script> @TICKETS@"
    page, key = form(tmp_path, report(tmp_path / "a.json", "REVIEW", text))
    assert "&lt;script&gt;alert(1)&lt;/script&gt; @TICKETS@" in page and text not in page
    assert not [word for word in ("VERDICT", "REFUSED", "REVIEW<", CASES[0].id) if word in page]
    assert key["replies"]["reply1"] == {"case": CASES[0].id, "backend": "test", "was": "open"}


def test_the_newest_result_counts(tmp_path: Path) -> None:
    new = report(tmp_path / "b.json", "PASS", "NEW")
    page, key = form(tmp_path, new, report(tmp_path / "a.json", "REVIEW", "OLD"))
    assert "NEW" in page and "OLD" not in page
    assert [reply["was"] for reply in key["replies"].values()] == ["accepted"]


def test_a_named_case_is_always_there(tmp_path: Path) -> None:
    good = [report(tmp_path / f"{n}.json", "PASS", "x", case.id) for n, case in enumerate(CASES)]
    args = [*map(str, good), "--out", str(tmp_path / "out"), "--accepted", "1"]
    for number, case in enumerate((CASES[1].id, CASES[-1].id)):
        out = tmp_path / f"out{number}"
        assert main([*args, "--out", str(out), "--always", case]) == 0
        key = json.loads((out / "key.json").read_text(encoding="utf-8"))
        assert [reply["case"] for reply in key["replies"].values()] == [case]
    assert main([*args, "--always", "nobody"]) == 1
    assert main([*args, "--always", CASES[1].id, "--always", CASES[2].id]) == 1  # room for one


def test_a_named_case_that_failed_is_an_error(tmp_path: Path) -> None:
    failed = report(tmp_path / "1.json", "FAIL", "x")
    args = [str(failed), "--out", str(tmp_path / "out"), "--always", CASES[0].id]
    assert main(args) == 1


@pytest.mark.parametrize(
    "step", ["prepare_customer_reply: HANDED_OVER", "write_note:draft: HITL_PAUSE"]
)
def test_a_warning_note_is_shown_without_the_unused_text(tmp_path: Path, step: str) -> None:
    path = report(tmp_path / "1.json", "REVIEW", "NOT USED")
    path.write_text(path.read_text().replace("prepare_customer_reply: PREPARED", step))
    page, _ = form(tmp_path, path)
    assert "Warning note for a person" in page and "is not in the report" in page
    assert "NOT USED" not in page and "has prepared no reply" not in page


def test_answers_belong_to_one_form_only(tmp_path: Path) -> None:
    path = report(tmp_path / "1.json", "PASS", "x")
    keys = []
    for name in ("a", "b"):
        assert main([str(path), "--out", str(tmp_path / name)]) == 0
        keys.append(json.loads((tmp_path / name / "key.json").read_text())["form"])
        assert f'data-form="{keys[-1]}"' in (tmp_path / name / "review-form.html").read_text(
            "utf-8"
        )
    assert keys[0] != keys[1]


def test_an_earlier_key_is_never_written_over(tmp_path: Path) -> None:
    args = [str(report(tmp_path / "1.json", "PASS", "x")), "--out", str(tmp_path / "out")]
    assert main(args) == 0
    before = (tmp_path / "out" / "key.json").read_text()
    assert main(args) == 1
    assert (tmp_path / "out" / "key.json").read_text() == before


def test_ten_different_tickets_without_held_out_ones(tmp_path: Path) -> None:
    _, key = form(tmp_path, report(tmp_path / "a.json", "PASS", "x"))
    held_out = {scenario.id for scenario in DATA.scenarios if scenario.held_out}
    chosen = [s for s in DATA.scenarios if s.id in key["tickets"].values()]
    assert len(chosen) == 10 and not held_out & {s.id for s in chosen}
    assert len({s.area for s in chosen}) == len({s.area for s in DATA.scenarios})


def test_an_unknown_case_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    held_out = next(scenario.id for scenario in DATA.scenarios if scenario.held_out)
    for number in ("nobody", held_out):
        path = report(tmp_path / "a.json", "PASS", "x", number)
        assert main([str(path), "--out", str(tmp_path / "out")]) == 1
        assert not (tmp_path / "out").exists() and number not in capsys.readouterr().err


def test_an_accepted_case_without_a_readable_text_takes_no_place(tmp_path: Path) -> None:
    case = CASES[0]
    title = "t1 r1, write_note:handover: HITL_PAUSE"
    path = report(tmp_path / "1.json", "PASS", "x")
    content = json.loads(path.read_text(encoding="utf-8"))
    content["scenarios"][0]["texts"] = [{"title": title, "body": "x"}]
    path.write_text(json.dumps(content), encoding="utf-8")
    _, key = form(tmp_path, path)
    assert case.id not in json.dumps(key["replies"])


def test_a_ticket_shows_its_fields_and_no_placeholder(tmp_path: Path) -> None:
    named = {case.id: case for case in load().scenarios if not case.held_out}
    for number, (case, seen) in enumerate(
        (
            ("fac_cold_office_overdue", "building: North wing"),
            ("pub_answer_opens_a_new_ticket", "Ticket [number of ticket 2]"),
        )
    ):
        assert case in named
        folder = tmp_path / str(number)
        folder.mkdir()
        page, _ = form(folder, report(folder / "a.json", "PASS", "x", case))
        assert seen in page and "{{ticket_number" not in page
