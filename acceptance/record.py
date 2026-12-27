"""A played case as a result of the shared report (``saf_testkit.results``)."""

from __future__ import annotations

from saf_testkit.results import Check, ScenarioResult, Status

from acceptance.stages import Played, Result
from ticket_set.schema import Scenario

#: ``DIFFERS`` is no pass: the rest of the ticket was not played.
#: ``n/a`` is no check at all: it is told as a sentence.
STATUS: dict[Result, Status] = {
    "ok": "PASS",
    "SKIP": "SKIP",
    "DIFFERS": "SKIP",
    "REVIEW": "REVIEW",
    "FAIL": "FAIL",
}
#: End of the name of a stage -> the stage of the report. The first that fits counts.
_PLACES = (
    ("ticket arrives", "S1"),
    ("investigation", "S3"),
    ("reply is prepared", "S4"),
    ("draft checked by code", "S4"),
    ("draft read", "S4"),
    ("reply is sent", "S6"),
    ("reply is stopped", "S6"),
    ("message arrives", "S7"),
    ("answers as expected", "S7"),
    ("not played", "S7"),
    ("cleaning", "S9"),
    ("every stage ran", "S9"),
)
OUTCOME = "S8"


def place(name: str) -> str:
    return next((found for end, found in _PLACES if name.endswith(end)), OUTCOME)


def record(scenario: Scenario, played: Played, seconds: float) -> ScenarioResult:
    result = ScenarioResult(scenario.id, scenario.title, seconds=seconds, texts=played.texts)
    for stage in sorted(played.stages, key=lambda s: place(s.name)):
        if stage.result == "n/a":
            result.stage(place(stage.name)).tell(f"Not applicable: {stage.name}. {stage.detail}")
            continue
        detail = f"DIFFERS: {stage.detail}" if stage.result == "DIFFERS" else stage.detail
        check = Check(f"{stage.ticket} {stage.name}", STATUS[stage.result], detail)
        result.stage(place(stage.name)).checks.append(check)
    sent = [s for s in played.stages if s.name.endswith("reply is sent") and s.result == "ok"]
    result.replies_sent = len(sent)
    result.replies_expected = sum(reply.approval == "approve" for reply in scenario.replies)
    return result
