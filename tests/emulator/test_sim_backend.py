"""T-09: ticket-sim against the emulator, and what the guard refuses."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from emulated import CORE_FIXTURES, VERSIONS, emulator_with
from saf_adapter_sdk import RunManifest, ValidationAdapterError
from saf_ticket_sim import cli

from saf_adapter_osticket.adapter import create_adapter
from saf_adapter_osticket.emulator import sim_backend
from saf_adapter_osticket.emulator.server import BridgeEmulator
from saf_adapter_osticket.emulator.sim_backend import (
    create_sim_backend,
    load_manifest,
    manifest_path,
)
from saf_adapter_osticket.errors import TestEndpointGuardError, TestModeDisabledError

SUITE = CORE_FIXTURES / "generic_suite_v1.jsonl"
LOCAL = "http://127.0.0.1:18185/api/ai-bridge/v1"
needs_core = pytest.mark.skipif(not SUITE.is_file(), reason="no checkout of support-agent-core")


@needs_core
@pytest.mark.parametrize("version", VERSIONS)
def test_generic_suite_on_the_emulator(
    version: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: Any
) -> None:
    monkeypatch.setenv("SAF_TEST_MODE", "1")
    state = tmp_path / "state"
    args = ["all", "--adapter", "osticket", "--backend", "emulator", "--fixtures", str(SUITE)]
    args += ["--knowledge", str(CORE_FIXTURES / "generic_knowledge_v1.jsonl")]
    args += ["--run-id", "e2e", "--state-dir", str(state)]
    code = cli.main([*args, "--set", f"osticket_version={version}"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    assert out["run"]["gen_09_timeout_reconcile"] == "SUCCEEDED"
    assert out["run"]["gen_10_occ_race"] == "STALE_CONTEXT_ABORT"
    assert len(out["run"]) == 10
    notes = sum(1 for outcome in out["run"].values() if outcome == "SUCCEEDED")
    # The colleague's note of gen_10 is the one more.
    assert out["cleanup"]["removed"] == out["seeded"] + notes + 1
    assert not out["cleanup"]["warnings"]
    assert load_manifest(manifest_path(state, "e2e")).created == []


def test_run_is_cleaned_without_touching_another(tmp_path: Path) -> None:
    suite = tmp_path / "s.jsonl"
    case = {"case_id": "one", "contact_ref": "a", "ticket": {"subject": "S", "body": "B"}}
    suite.write_text(json.dumps(case), encoding="utf-8")
    backend = create_sim_backend({"state_dir": str(tmp_path)})

    async def go() -> None:
        first, second = await backend.seed(suite, "r-1"), await backend.seed(suite, "r-2")
        with pytest.raises(ValidationAdapterError, match="still has seeded objects"):
            await backend.seed(suite, "r-1")
        await backend.cleanup(first)
        report = await backend.verify(second, {"cases": {"one": {"thread_count": 1}}})
        assert report.ok and report.passed
        assert not (await backend.verify(first, {})).ok
        await backend.aclose()

    asyncio.run(go())


@pytest.mark.parametrize(
    "config",
    [
        {"bridge_url": LOCAL},
        {"bridge_url": "https://helpdesk.example.test/api/ai-bridge/v1", "allow_live": True},
        {"bridge_url": LOCAL, "allow_live": True, "test_key_env": "OSTICKET_NO_SUCH_KEY"},
    ],
)
def test_live_system_is_refused_before_a_request(
    config: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """EC-09-04."""
    monkeypatch.setenv("OSTICKET_TEST_KEY", "t" * 43)
    monkeypatch.setenv("OSTICKET_READING_KEY", "r" * 43)

    def no_client(*_: object) -> None:
        raise AssertionError("a client was built")

    monkeypatch.setattr(sim_backend, "live_http", no_client)
    backend = create_sim_backend({"backend": "live", "state_dir": str(tmp_path), **config})
    with pytest.raises(TestEndpointGuardError):
        backend.adapter()
    with pytest.raises(TestEndpointGuardError):
        asyncio.run(backend.seed(tmp_path / "none.jsonl", "r"))


@pytest.mark.parametrize("name", ["test_key_env", "reading_key_env"])
def test_a_key_in_place_of_its_variable_is_not_repeated(name: str) -> None:
    key = "synthetic-private-value-of-forty-three-chars"
    config = {"backend": "live", "allow_live": True, "bridge_url": LOCAL, name: key}
    with pytest.raises(ValidationAdapterError, match=name) as caught:
        create_sim_backend(config)
    assert key not in f"{caught.value!r} {caught.value.__cause__!r}"


def test_wrong_live_settings_are_an_error_of_the_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OSTICKET_TEST_KEY", "t" * 43)
    config = {"backend": "live", "allow_live": True, "bridge_url": LOCAL}
    backend = create_sim_backend({**config, "department_scopes": {"no-number": "support"}})
    with pytest.raises(ValidationAdapterError, match="department_scopes") as caught:
        backend.adapter()
    assert "input_value" not in str(caught.value)


def test_helpdesk_without_test_mode_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """EC-09-06: nothing is created, and no manifest claims it."""
    emulator = emulator_with(test_mode=False)
    monkeypatch.setenv("OSTICKET_TEST_KEY", "t" * 43)
    monkeypatch.setattr(sim_backend, "live_http", lambda *_: emulator.http("test"))
    config = {"backend": "live", "allow_live": True, "bridge_url": LOCAL}
    backend = create_sim_backend({**config, "state_dir": str(tmp_path)})
    with pytest.raises(TestModeDisabledError):
        asyncio.run(backend.seed(tmp_path / "none.jsonl", "r"))
    assert emulator.desk.store.all("ticket") == [] and list(tmp_path.iterdir()) == []


def _live_run(
    emulator: BridgeEmulator, monkeypatch: pytest.MonkeyPatch, state: Path, ticket: int
) -> int:
    """``ticket-sim run`` with the manifest of an earlier day, at a stand played by ``emulator``."""
    keys = {"r" * 43: "reading", "t" * 43: "test"}
    monkeypatch.setenv("SAF_TEST_MODE", "1")
    monkeypatch.setenv("OSTICKET_READING_KEY", "r" * 43)
    monkeypatch.setenv("OSTICKET_TEST_KEY", "t" * 43)
    monkeypatch.setattr(sim_backend, "live_http", lambda _, key: emulator.http(keys[key]))
    suite = state / "suite.jsonl"
    case = {"case_id": "one", "contact_ref": "a", "ticket": {"subject": "S", "body": "B"}}
    suite.write_text(json.dumps(case), encoding="utf-8")
    created = [{"kind": "tickets", "id": str(ticket), "case_id": "one", "key": "one"}]
    old = RunManifest(run_id="old", backend="osticket-live", created=created)
    sim_backend.write_manifest(manifest_path(state, "old"), old)
    args = ["run", "--adapter", "osticket", "--backend", "live", "--allow-live-sandbox"]
    args += ["--fixtures", str(suite), "--run-id", "old", "--state-dir", str(state)]
    return cli.main([*args, "--set", f"bridge_url={LOCAL}"])


@pytest.mark.parametrize("test_mode", [False, True])
def test_a_run_with_an_old_manifest_writes_only_in_test_mode(
    test_mode: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The helpdesk was in test mode when the tickets were seeded; now it can be a real one."""
    emulator = emulator_with(test_mode=test_mode)
    customer = emulator.desk.add_user("a@run00001.example.test", "A", None, None)
    ticket = emulator.desk.add_ticket(customer, "S", "2026-12-23T09:00:00Z")
    code = _live_run(emulator, monkeypatch, tmp_path, ticket)
    out = json.loads(capsys.readouterr().out)
    assert emulator.notes_stored.get(ticket, 0) == int(test_mode)
    if test_mode:
        assert (code, out["run"]) == (0, {"one": "SUCCEEDED"})
    else:  # the whole run stops, not only this case
        assert code == 3 and out["error"].startswith("TestModeDisabledError")


def test_reading_needs_no_test_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    emulator = emulator_with(test_mode=False)
    monkeypatch.setenv("OSTICKET_READING_KEY", "r" * 43)
    monkeypatch.setenv("OSTICKET_TEST_KEY", "t" * 43)
    monkeypatch.setattr(sim_backend, "live_http", lambda *_: emulator.http())
    backend = create_sim_backend({"backend": "live", "allow_live": True, "bridge_url": LOCAL})
    assert asyncio.run(backend.adapter().list_directory_and_acl()).groups


@pytest.mark.parametrize("run_id", ["../x", "a/b", "", "x" * 65, "a\n"])
def test_run_id_is_no_path(run_id: str, tmp_path: Path) -> None:
    with pytest.raises(ValidationAdapterError):
        manifest_path(tmp_path, run_id)


def test_state_file_survives_a_restart_and_a_broken_case_is_an_error(tmp_path: Path) -> None:
    config = {"emulator": {"data_db": str(tmp_path / "e.db")}}

    first = emulator_with(data_db=tmp_path / "e.db")
    first.desk.add_ticket(
        first.desk.add_user("a@run00001.example.test", "A", None, None), "S", "2026-12-23T09:00:00Z"
    )
    first.desk.store.close()

    async def go() -> None:
        adapter = create_adapter(config)
        assert (await adapter.get_ticket_bundle("1")).subject == "S"
        await adapter.add_internal_note("1", "Text", "saf-test-0001")
        await adapter.aclose()
        again = create_adapter(config)
        assert await again.find_note_by_correlation_id("1", "saf-test-0001") is not None
        await again.aclose()

    asyncio.run(go())
    broken = tmp_path / "broken.jsonl"
    broken.write_text('{"case_id": "x"}', encoding="utf-8")
    with pytest.raises(ValidationAdapterError):
        create_adapter({"emulator": {"data_file": str(broken)}})
