"""OT-05: the search questions through the real CLI and MCP server. The model is a script."""

from __future__ import annotations

from pathlib import Path

from saf_testkit.search_run import NAMES, Options, run

from acceptance.search_questions import HELPDESK, run_main


def test_the_search_questions_pass_with_the_scripted_model(tmp_path: Path) -> None:
    result = run(HELPDESK, Options(tmp_path / "out"))
    checks = [(s.number, c) for s in result.scenarios for c in s.stages["S3"].checks]
    assert [(n, c) for n, c in checks if c.status != "PASS"] == []
    assert result.planned == list(NAMES) and result.status == "PASS"


def test_only_a_supported_version_is_started() -> None:
    assert run_main(["--docker"]) == 2
    assert run_main(["--docker", "1.15.0", "--out", "never"]) == 2
