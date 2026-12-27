"""T-09: field changes are built and off. Both switches, both keys, all or nothing."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from emulated import ALL_FIELDS, VERSIONS, Wired, wire
from saf_adapter_sdk import (
    AuthError,
    CapabilityNotSupportedError,
    ChangeNotPossibleError,
    ConnectionFacts,
    FieldChange,
    MetadataChangeRequest,
    MetadataPatch,
    NotFoundError,
    SilentWriteFailureError,
    StaleContextError,
    ValidationAdapterError,
    WriteTimeoutUnknownOutcome,
)

from saf_adapter_osticket.config import parse_settings
from saf_adapter_osticket.errors import BRIDGE_FIELDS, FIELDS, Refusal, read_error, translated

STAFF = (*ALL_FIELDS, "staff")


def on(faults: tuple[str, ...] = (), **options: Any) -> Wired:
    return wire(faults, **{"apply_fields": ALL_FIELDS, "bridge_fields": STAFF, **options})


def request(w: Wired, *changes: FieldChange, minutes: float = 5) -> MetadataChangeRequest:
    return MetadataChangeRequest(
        ticket_id=w.ticket,
        changes=changes,
        expected_version=w.emulator.desk.version_token(w.row),
        correlation_id="saf-change-0001",
        not_after=datetime.now(UTC) + timedelta(minutes=minutes),
    )


CLOSE = FieldChange(field="status_ref", old_value="1", new_value="3")
TEAM = FieldChange(field="assigned_team_ref", old_value=None, new_value="1")
STAFF_CHANGE = FieldChange(field="assigned_staff_ref", old_value=None, new_value="5")


@pytest.mark.parametrize(
    ("own", "bridge"), [((), ()), (ALL_FIELDS, ()), ((), STAFF), (("status",), ("team",))]
)
def test_one_switch_alone_changes_nothing(own: tuple[str, ...], bridge: tuple[str, ...]) -> None:
    w = wire(apply_fields=own, bridge_fields=bridge)
    assert asyncio.run(w.adapter.get_capabilities()).metadata_apply_fields == frozenset()
    before = w.emulator.desk.version_token(w.row)
    with pytest.raises(CapabilityNotSupportedError):
        asyncio.run(w.adapter.apply_metadata_change(request(w, CLOSE)))
    plan = asyncio.run(w.adapter.plan_metadata_change(w.ticket, MetadataPatch(status_ref="3")))
    assert "field_not_enabled:status_ref" in plan.refused and plan.changes == (CLOSE,)
    assert w.emulator.desk.version_token(w.row) == before and w.posts("/metadata") == 1


@pytest.mark.parametrize("version", VERSIONS)
def test_approved_change_is_sent_once_with_the_action_key(version: str) -> None:
    w = on(version=version)
    done = asyncio.run(w.adapter.apply_metadata_change(request(w, TEAM)))
    assert done.ok and w.row["team_id"] == 1
    keys = [k for m, p, k in w.emulator.requests if p.endswith("/metadata")]
    assert keys == ["action", "reading"]  # the change, and the dry run that confirms it


def test_one_impossible_field_refuses_the_whole_change() -> None:
    w = on()
    w.row["closing_refused"] = ["open_tasks", "required_field_missing"]
    before = w.emulator.desk.version_token(w.row)
    with pytest.raises(ChangeNotPossibleError) as caught:
        asyncio.run(w.adapter.apply_metadata_change(request(w, TEAM, CLOSE)))
    assert set(caught.value.reasons) == {"open_tasks", "required_field_missing"}
    assert w.row["team_id"] is None and w.emulator.desk.version_token(w.row) == before


def test_a_person_is_not_assigned_without_the_own_switch() -> None:
    """The connector refuses a field that only the bridge enables."""
    with pytest.raises(ValidationAdapterError):
        parse_settings({"apply_fields": ["owner"]})
    w = on()
    caps = asyncio.run(w.adapter.get_capabilities())
    assert "assigned_staff_ref" not in caps.metadata_apply_fields
    with pytest.raises(ChangeNotPossibleError, match="field_not_enabled:assigned_staff_ref"):
        asyncio.run(w.adapter.apply_metadata_change(request(w, TEAM, STAFF_CHANGE)))
    assert w.posts("/metadata") == 0


@pytest.mark.parametrize(
    ("change", "minutes", "error", "text"),
    [
        (CLOSE, -1, ChangeNotPossibleError, "approval_expired"),
        (CLOSE.model_copy(update={"old_value": "2"}), 5, StaleContextError, None),
        (CLOSE.model_copy(update={"old_value": "Open"}), 5, StaleContextError, None),
        (CLOSE.model_copy(update={"new_value": "Closed"}), 5, ChangeNotPossibleError, "target"),
        (CLOSE.model_copy(update={"new_value": "4"}), 5, ChangeNotPossibleError, "not_allowed"),
    ],
)
def test_a_wrong_approval_changes_nothing(
    change: FieldChange, minutes: float, error: type[Exception], text: str | None
) -> None:
    w = on()
    before = w.emulator.desk.version_token(w.row)
    with pytest.raises(error, match=text):
        asyncio.run(w.adapter.apply_metadata_change(request(w, change, minutes=minutes)))
    assert w.emulator.desk.version_token(w.row) == before


def test_lost_answer_is_not_repeated_and_a_new_plan_shows_it() -> None:
    w = on(("metadata_timeout_after_commit",))
    with pytest.raises(WriteTimeoutUnknownOutcome):
        asyncio.run(w.adapter.apply_metadata_change(request(w, CLOSE)))
    assert w.posts("/metadata") == 1
    plan = asyncio.run(w.adapter.plan_metadata_change(w.ticket, MetadataPatch(status_ref="3")))
    assert plan.changes == ()


def test_acknowledged_but_not_made() -> None:
    w = on(("metadata_silent",))
    with pytest.raises(SilentWriteFailureError):
        asyncio.run(w.adapter.apply_metadata_change(request(w, CLOSE)))


def test_without_the_action_key_nothing_is_changed() -> None:
    w = on(action_key=False)
    with pytest.raises(AuthError):
        asyncio.run(w.adapter.apply_metadata_change(request(w, CLOSE)))
    assert w.posts("/metadata") == 0


def test_the_name_is_read_with_the_action_key_only() -> None:
    w = on(apply_fields=STAFF)
    shown = asyncio.run(w.adapter.describe_metadata_change(w.ticket, (STAFF_CHANGE,)))
    assert shown.staff_names == {"5": "Test Agent 5"} and shown.is_test_target
    assert "Test Agent" not in repr(shown) + shown.model_dump_json()
    assert [k for _, p, k in w.emulator.requests if p.endswith("/metadata")] == ["action"]
    assert asyncio.run(w.adapter.apply_metadata_change(request(w, STAFF_CHANGE))).ok
    assert w.row["staff_id"] == 5
    without = on(apply_fields=STAFF, action_key=False)
    with pytest.raises(AuthError):
        asyncio.run(without.adapter.describe_metadata_change(without.ticket, (STAFF_CHANGE,)))


def test_a_real_helpdesk_is_changed_in_test_mode_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever the core says: the connector looks at the connection and at the bridge's answer."""
    w = on()
    monkeypatch.setattr(w.adapter.bridge, "connection", ConnectionFacts)
    asyncio.run(w.adapter.apply_metadata_change(request(w, TEAM)))
    w.emulator.test_mode = False  # after the connector's start: it asks again
    assert not asyncio.run(w.adapter.describe_metadata_change(w.ticket, (CLOSE,))).is_test_target
    with pytest.raises(ChangeNotPossibleError, match="not_a_test_target"):
        asyncio.run(w.adapter.apply_metadata_change(request(w, CLOSE)))
    assert w.row["status_id"] == 1


def test_the_last_look_is_directly_before_the_write() -> None:
    """The emergency switch may be used while the connector still reads or waits for its limit."""
    w = on()
    before = w.emulator.desk.version_token(w.row)

    def stop() -> None:
        raise RuntimeError("switched off")

    with pytest.raises(RuntimeError, match="switched off"):
        asyncio.run(w.adapter.apply_metadata_change(request(w, CLOSE), stop))
    assert w.emulator.desk.version_token(w.row) == before
    assert [k for _, p, k in w.emulator.requests if p.endswith("/metadata")] == []
    looks: list[int] = []
    asyncio.run(
        w.adapter.apply_metadata_change(
            request(w, CLOSE), lambda: looks.append(w.posts("/metadata"))
        )
    )
    assert looks == [0] and w.row["status_id"] == 3


def test_which_installation_and_what_a_status_means() -> None:
    w = on()
    shown = asyncio.run(w.adapter.describe_metadata_change(w.ticket, (CLOSE,)))
    assert shown.system_id == asyncio.run(w.adapter.bridge.health()).installation_id
    assert shown.status_states["1"] == "open" and shown.status_states["3"] == "closed"


@pytest.mark.parametrize("known", [True, False])
def test_name_of_a_person_goes_nowhere(
    known: bool, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also if the bridge wrongly sends it with the reading key."""
    caplog.set_level(logging.DEBUG)
    w = on()
    name = "Synthetic Colleague"
    monkeypatch.setattr(w.emulator, "_staff_names", lambda key, changes: {"5": name})
    patch = MetadataPatch(assigned_staff_ref="5") if known else MetadataPatch(status_ref="3")
    plan = asyncio.run(w.adapter.plan_metadata_change(w.ticket, patch))
    done = asyncio.run(w.adapter.apply_metadata_change(request(w, CLOSE)))
    with pytest.raises(ChangeNotPossibleError) as caught:
        asyncio.run(w.adapter.apply_metadata_change(request(w, STAFF_CHANGE)))
    seen = [plan.model_dump_json(), repr(plan), done.model_dump_json(), repr(done)]
    assert name not in " ".join([*seen, str(caught.value), repr(caught.value), caplog.text])
    assert caplog.text  # something was logged at all


def test_plan_of_a_tag_and_of_an_unknown_value() -> None:
    w = on()
    patch = MetadataPatch(tags=["x"], status_ref="Closed")
    plan = asyncio.run(w.adapter.plan_metadata_change(w.ticket, patch))
    assert plan.changes == ()
    assert plan.refused == ("field_not_enabled:tags", "target_not_available")
    with pytest.raises(NotFoundError):
        asyncio.run(w.adapter.plan_metadata_change("999", patch))


@pytest.mark.parametrize("field", sorted(FIELDS))
def test_names_are_translated(field: str) -> None:
    assert translated(f"field_not_enabled:{field}") == f"field_not_enabled:{FIELDS[field]}"
    assert BRIDGE_FIELDS[FIELDS[field]] == field


REASONS = (
    "required_field_missing",
    "open_tasks",
    "topic_missing",
    "locked",
    "ticket_archived",
    "ticket_merged",
    "ticket_closed",
    "status_not_allowed",
    "no_permission",
    "target_not_available",
    "approval_expired",
)


@pytest.mark.parametrize("reason", REASONS)
def test_every_reason_reaches_the_core(reason: str) -> None:
    body = {"error_code": "ACTION_NOT_POSSIBLE", "reasons": [reason, "with spaces <b>"]}
    error = read_error(Refusal.of(409, body, 1))
    assert isinstance(error, ChangeNotPossibleError) and error.reasons == (reason,)
