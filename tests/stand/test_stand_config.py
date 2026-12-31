"""Checks of the stand configuration that need no Docker (part of the normal CI)."""

from __future__ import annotations

import argparse
import re
import secrets
import stat
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
import results
import stand
from panel import PanelError, StaffPanel
from stand import Secret

VERSIONS = sorted(stand.load_versions())


def test_the_supported_versions_are_available() -> None:
    assert set(VERSIONS) == {"1.18.5", "1.17.9", "1.18.1", "1.16.6"}


@pytest.mark.parametrize("version", VERSIONS)
def test_archive_and_base_images_are_pinned(version: str) -> None:
    spec = stand.load_versions()[version]
    assert re.fullmatch(r"[0-9a-f]{64}", spec.sha256)
    for image in (spec.php_image, spec.mariadb_image, spec.mailpit_image):
        assert re.fullmatch(r"[a-z/]+:[\w.-]+@sha256:[0-9a-f]{64}", image)


def test_ports_differ_so_that_versions_run_side_by_side() -> None:
    specs = stand.load_versions().values()
    ports = [port for spec in specs for port in (spec.web_port, spec.mail_port)]
    assert len(ports) == len(set(ports))


def test_unknown_version_is_refused() -> None:
    with pytest.raises(stand.StandError, match="unknown version"):
        stand.Stand("9.9.9")


def test_passwords_are_generated_once_and_kept_private(tmp_path: Path) -> None:
    first = stand.Stand("1.18.5", state_dir=tmp_path / "a")
    second = stand.Stand("1.18.5", state_dir=tmp_path / "b")
    env = first.write_env()
    assert first.write_env() == env
    assert second.write_env()["OST_ADMIN_PASSWORD"] != env["OST_ADMIN_PASSWORD"]
    assert len({env[name] for name in stand.SECRET_NAMES}) == len(stand.SECRET_NAMES)
    assert all(len(env[name]) >= 20 for name in stand.SECRET_NAMES)
    if sys.platform != "win32":
        assert stat.S_IMODE(first.env_file.stat().st_mode) == 0o600


def test_every_docker_object_has_the_prefix(tmp_path: Path) -> None:
    one = stand.Stand("1.18.5", state_dir=tmp_path)
    assert one.project == "saf-ost-1-18-5"
    assert one.write_env()["OST_IMAGE"] == "saf-ost-osticket:1.18.5"


def test_down_removes_the_stands_of_runs_only_when_asked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Seen once: it removed the stand of a demo that was still playing."""
    named = "saf-ost-1-18-1\nsaf-ost-1-18-1-run-ab12\nsaf-ost-1-18-5-run-cd34\nother\n"
    removed: list[str] = []
    monkeypatch.setattr(stand, "_run", lambda command: named)
    monkeypatch.setattr(stand.Stand, "down", lambda self: removed.append(self.project))
    assert stand.main(["down", "1.18.1"]) == 0
    assert removed == ["saf-ost-1-18-1"]
    said = capsys.readouterr().out
    assert "saf-ost-1-18-1-run-ab12" in said and "--runs" in said and "cd34" not in said
    removed.clear()
    assert stand.main(["down", "1.18.1", "--runs"]) == 0
    assert removed == ["saf-ost-1-18-1", "saf-ost-1-18-1-run-ab12"]
    assert capsys.readouterr().out == ""


def test_down_works_without_the_plugin_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[tuple[str, ...]] = []
    monkeypatch.setenv("OST_BRIDGE_PATH", str(tmp_path / "missing"))
    monkeypatch.setattr(stand.Stand, "_compose", lambda _, *command: commands.append(command))
    one = stand.Stand("1.18.5", state_dir=tmp_path)
    one.down()
    assert [command[0] for command in commands] == ["down"]
    assert not one.env_file.exists()


@pytest.mark.parametrize("command", ["up", "down", "smoke"])
def test_a_command_needs_a_version_or_all(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(stand, "_run", _no_docker)
    assert stand.main([command]) == 1
    assert "name a version" in capsys.readouterr().err


def test_smoke_does_not_remove_an_existing_stand(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[str] = []

    def smoke(version: str, _: object) -> bool:
        started.append(version)
        return True

    monkeypatch.setattr(stand, "existing", lambda version: ["saf-ost-1-18-5"])
    monkeypatch.setattr(stand, "_suite", smoke)
    assert stand.main(["smoke", "all"]) == 1
    assert "--replace" in capsys.readouterr().err
    assert started == []
    assert stand.main(["smoke", "1.18.5", "--replace"]) == 0
    assert started == ["1.18.5"]


@pytest.mark.parametrize("kind", ["container", "volume", "network"])
@pytest.mark.parametrize("project", ["saf-ost-1-18-5", "saf-ost-1-18-5-run-abc"])
def test_whatever_is_left_of_a_stand_is_found(
    kind: str, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A volume without containers holds somebody's data too."""

    def listed(command: list[str], **_: object) -> str:
        return f"{project}\nsaf-ost-1-18-1\nsomething-else\n" if command[1] == kind else ""

    monkeypatch.setattr(stand, "_run", listed)
    assert stand.existing("1.18.5") == [project]


def test_a_failed_login_does_not_show_the_password() -> None:
    password = secrets.token_urlsafe(24)
    page = '<input name="__CSRFToken__" value="t"/>'
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=page))
    with StaffPanel("http://stand.test", transport) as panel, pytest.raises(PanelError) as failed:
        panel.login("standadmin", Secret(password))
    report = str(failed.getrepr(style="long", funcargs=True))
    assert "Secret(" in report
    assert password not in report


def test_a_command_that_takes_too_long_does_not_show_a_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = secrets.token_urlsafe(24)

    def slow(command: list[str], **options: object) -> None:
        assert options["input"] == key
        raise subprocess.TimeoutExpired([*command, key], 1)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(stand.StandError, match="no answer") as failed:
        stand.Stand("1.18.5").exec("osticket", "php", stdin=Secret(key))
    assert key not in str(failed.getrepr(style="long", funcargs=True))


def test_endpoints_checks_for_an_existing_stand_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OST_RESULTS", str(tmp_path))
    monkeypatch.setattr(stand, "existing", lambda version: ["saf-ost-1-18-5"])
    monkeypatch.setattr(subprocess, "run", _no_docker)
    results.note("1.18.5", "getHealth", {"passed": True, "checks": 1})
    assert stand.main(["endpoints", "1.18.5"]) == 1
    assert results.read("1.18.5") != {}


def test_each_week_another_version_and_none_is_left_out() -> None:
    first = date(2026, 12, 28)
    weeks = [stand.version_of_the_week(VERSIONS, first + timedelta(weeks=n)) for n in range(8)]
    assert sorted(weeks[:4]) == VERSIONS and weeks[4:] == weeks[:4]
    same = {stand.version_of_the_week(VERSIONS, first + timedelta(days=n)) for n in range(7)}
    assert same == {weeks[0]}


@pytest.fixture
def neighbours(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Both other repositories, as far as the weekly run looks at them."""
    (tmp_path / "osticket-ai-bridge/docs").mkdir(parents=True)
    (tmp_path / "osticket-ai-bridge/docs/openapi.yaml").touch()
    (tmp_path / "support-agent-core/fixtures").mkdir(parents=True)
    monkeypatch.setattr(stand, "REPOSITORIES", tmp_path)
    monkeypatch.setattr(stand, "bridge_path", lambda: tmp_path)
    monkeypatch.setattr(stand, "_down", _no_docker)  # it would also remove stands of others
    return tmp_path


@pytest.mark.parametrize("wrong", ["endpoints", "bridge", None])
def test_the_weekly_run_is_red_if_one_part_is(
    neighbours: Path, monkeypatch: pytest.MonkeyPatch, wrong: str | None
) -> None:
    done: list[str] = []

    def part(_: object, options: argparse.Namespace) -> int:
        done.append(options.command)
        return int(options.command == wrong)

    monkeypatch.setattr(stand, "existing", lambda version: [])
    for name in ("_run_endpoints", "_run_suite"):
        monkeypatch.setattr(stand, name, part)
    assert stand.main(["weekly"]) == int(wrong is not None)
    assert done == ["endpoints", "bridge"]


@pytest.mark.parametrize("without", ["osticket-ai-bridge", "support-agent-core"])
def test_the_weekly_run_needs_both_repositories(
    neighbours: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    without: str,
) -> None:
    (neighbours / without).rename(neighbours / "elsewhere")
    monkeypatch.setattr(stand, "_run", _no_docker)
    assert stand.main(["weekly"]) == 1
    assert without in capsys.readouterr().err


@pytest.mark.parametrize("since", [0, 1, 2])
def test_the_weekly_run_leaves_the_stand_of_others_alone(
    neighbours: Path, monkeypatch: pytest.MonkeyPatch, since: int
) -> None:
    """Also one that somebody starts while the weekly run is at work."""
    looks: list[str] = []

    def existing(version: str) -> list[str]:
        looks.append(version)
        return ["saf-ost-1-18-5"] if len(looks) > since else []

    monkeypatch.setattr(stand, "existing", existing)
    monkeypatch.setattr(stand, "_suite", lambda *_: True)
    monkeypatch.setattr(results, "forget", lambda _: None)
    ended: subprocess.CompletedProcess[str] = subprocess.CompletedProcess([], 0)
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: ended)
    assert stand.main(["weekly"]) == 1


def _no_docker(*_: object, **__: object) -> str:
    raise AssertionError("Docker must not be called")


def test_a_missing_plugin_folder_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OST_BRIDGE_PATH", str(tmp_path / "missing"))
    with pytest.raises(stand.StandError, match="OST_BRIDGE_PATH"):
        stand.Stand("1.18.5", state_dir=tmp_path).write_env()
