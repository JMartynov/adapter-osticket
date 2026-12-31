"""Starts, tests and removes the local osTicket test stands.

    python docker/stand.py list
    python docker/stand.py up 1.18.5 [--tmpfs]
    python docker/stand.py smoke 1.18.5     (or: smoke all)
    python docker/stand.py bridge 1.18.5    (or: bridge all) tests osticket-ai-bridge
    python docker/stand.py endpoints all    every endpoint, emulator and versions, one table
    python docker/stand.py weekly           endpoints and bridge of this week's version
    python docker/stand.py down 1.18.5      (or: down all) [--runs]

``smoke``, ``bridge``, ``endpoints`` and ``weekly`` refuse to touch a stand that exists
already; ``--replace`` removes it first. ``down`` leaves the stands of acceptance runs and demos
alone, because a killed run looks like a working one; ``--runs`` removes them, too.

Local tests only: ports are bound to 127.0.0.1 and all mail stays in Mailpit. Every Docker object
carries the prefix ``saf-ost-``; nothing else is touched. Needs only Python's standard library.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import results

HERE = Path(__file__).resolve().parent
STATE_DIR = HERE / ".run"
STUB = HERE / "plugin-stub"
REPOSITORIES = HERE.parent.parent
PREFIX = "saf-ost"
SECRET_NAMES = (
    "OST_ADMIN_PASSWORD",
    "OST_DB_PASSWORD",
    "OST_DB_ROOT_PASSWORD",
    "OST_BRIDGE_TEST_KEY",
)
START_TIMEOUT_S = 300
COMMAND_TIMEOUT_S = 180
BUILD_TIMEOUT_S = 1800


class StandError(RuntimeError):
    """The stand cannot do what was asked; the message says why."""


@dataclass(frozen=True)
class VersionSpec:
    sha256: str
    php_image: str
    mariadb_image: str
    mailpit_image: str
    web_port: int
    mail_port: int


def load_versions(path: Path = HERE / "versions.toml") -> dict[str, VersionSpec]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    mailpit = data["mailpit_image"]
    return {
        version: VersionSpec(mailpit_image=mailpit, **values)
        for version, values in data["versions"].items()
    }


def bridge_path() -> Path:
    """The plugin folder to mount: OST_BRIDGE_PATH, else the sibling checkout, else the stub."""
    if chosen := os.environ.get("OST_BRIDGE_PATH"):
        path = Path(chosen).resolve()
        if not (path / "plugin.php").is_file():
            raise StandError("OST_BRIDGE_PATH does not point to a folder with a plugin.php")
        return path
    sibling = REPOSITORIES / "osticket-ai-bridge/include/plugins/ai-bridge"
    return sibling if (sibling / "plugin.php").is_file() else STUB


class Secret(str):
    """A key or password. Test output and tracebacks show arguments by ``repr``: not this one."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "Secret()"


def _run(
    command: Sequence[str], *, timeout: int = COMMAND_TIMEOUT_S, stdin: Secret | None = None
) -> str:
    # Variables of the shell would win over Compose's file, so ours are taken out.
    env = {name: value for name, value in os.environ.items() if not name.startswith("OST_")}
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            input=stdin,
            check=False,
        )
    except FileNotFoundError as error:
        raise StandError(f"{command[0]} is not installed") from error
    except subprocess.TimeoutExpired:  # its text has the whole command
        raise StandError(f"no answer from Docker after {timeout} seconds") from None
    if done.returncode != 0:
        raise StandError(f"Docker reported an error:\n{(done.stderr or done.stdout)[-3000:]}")
    return done.stdout


#: Between the name of a version's stand and the name of the run that has its own.
_RUN = "-run-"


def _project(version: str) -> str:
    return f"{PREFIX}-{version.replace('.', '-')}"


def existing(version: str) -> list[str]:
    """The Docker projects of this version: its usual stand and those of runs."""
    label = "com.docker.compose.project"
    shown = ["--filter", f"label={label}", "--format", f'{{{{.Label "{label}"}}}}']
    found: set[str] = set()
    for kind, extra in (("container", ["--all"]), ("volume", []), ("network", [])):
        found |= set(_run(["docker", kind, "ls", *extra, *shown]).split())
    usual = _project(version)
    return sorted(name for name in found if name == usual or name.startswith(usual + _RUN))


class Stand:
    """One osTicket version with its database and mail catcher."""

    def __init__(
        self, version: str, *, tmpfs: bool = False, state_dir: Path = STATE_DIR, run: str = ""
    ) -> None:
        """``run`` gives a stand Docker objects of its own, so that it can never remove another."""
        versions = load_versions()
        if version not in versions:
            raise StandError(f"unknown version {version!r}; known: {', '.join(versions)}")
        self.version = version
        self.spec = versions[version]
        self.run = run
        self.project = _project(version) + (f"{_RUN}{run}" if run else "")
        self.env_file = state_dir / (f"{version}{_RUN}{run}.env" if run else f"{version}.env")
        self.web_url = f"http://127.0.0.1:{self.spec.web_port}"
        self.mail_url = f"http://127.0.0.1:{self.spec.mail_port}"
        self._tmpfs = tmpfs

    # ------------------------------------------------------------------------- life cycle

    def up(self) -> None:
        self.write_env()
        self._compose("build", timeout=BUILD_TIMEOUT_S)
        try:
            self._compose(
                *("up", "--detach", "--wait", "--wait-timeout", str(START_TIMEOUT_S)),
                timeout=START_TIMEOUT_S + 60,
            )
        except StandError as error:
            log = self._compose("logs", "--no-color", "--tail", "40", "osticket")
            raise StandError(f"{error}\nLast log lines of osTicket:\n{log}") from error

    def down(self) -> None:
        """Removes containers, networks, volumes and the generated passwords. Images stay."""
        # The plugin folder may be gone by now; Compose only needs some value here.
        self.write_env(bridge=HERE / "plugin-stub")
        self._compose("down", "--volumes", "--remove-orphans", "--timeout", "5")
        self.env_file.unlink()

    def leftovers(self) -> list[str]:
        """Docker objects of this stand that still exist (images are kept on purpose)."""
        label = f"label=com.docker.compose.project={self.project}"
        found = []
        for kind, extra in (("container", ["--all"]), ("volume", []), ("network", [])):
            listing = _run(["docker", kind, "ls", *extra, "--quiet", "--filter", label])
            found += [f"{kind} {name}" for name in listing.split()]
        return found

    # ------------------------------------------------------------------------ inspection

    def containers(self) -> dict[str, dict[str, Any]]:
        """What Docker reports about the running containers, by service."""
        ids = self._compose("ps", "--all", "--quiet").split()
        boxes = json.loads(_run(["docker", "container", "inspect", *ids]))
        return {box["Config"]["Labels"]["com.docker.compose.service"]: box for box in boxes}

    def network(self, name: str) -> dict[str, Any]:
        found: dict[str, Any] = json.loads(_run(["docker", "network", "inspect", name]))[0]
        return found

    def states(self) -> dict[str, str]:
        rows = self._compose("ps", "--all", "--format", "json").splitlines()
        return {row["Service"]: row["Health"] or row["State"] for row in map(json.loads, rows)}

    def logs(self, service: str) -> str:
        return self._compose("logs", "--no-color", "--no-log-prefix", service)

    def exec(self, service: str, *command: str, stdin: Secret | None = None) -> str:
        """Secrets go through ``stdin``: a command is visible in the list of processes."""
        return self._compose("exec", "--no-TTY", service, *command, stdin=stdin)

    def query(self, sql: str) -> list[list[str]]:
        """Reads from the stand's database. For tests only: the connector never does this."""
        client = 'MYSQL_PWD="$MARIADB_PASSWORD" exec mariadb -u osticket -N -B osticket -e "$1"'
        out = self.exec("db", "sh", "-c", client, "sh", sql)
        return [line.split("\t") for line in out.splitlines()]

    def host_address(self) -> str:
        """The address from which osTicket sees requests of this computer."""
        return self.exec("osticket", "getent", "hosts", "gateway").split()[0]

    def can_connect(self, host: str, port: int) -> bool:
        """Whether the osTicket container can open a connection to ``host``."""
        code = "exit(@fsockopen($argv[1], (int) $argv[2], $e, $m, 4) ? 0 : 7);"
        script = 'php -r "$1" "$2" "$3" && echo open || test $? -eq 7'
        return "open" in self.exec("osticket", "sh", "-c", script, "sh", code, host, str(port))

    def core_differences(self) -> list[str]:
        """Files that differ from the official archive, apart from configuration."""
        script = "sh /opt/osticket/check_core.sh || test $? -eq 1"
        return self.exec("osticket", "sh", "-c", script).splitlines()

    # --------------------------------------------------------------------------- helpers

    def write_env(self, bridge: Path | None = None) -> dict[str, str]:
        """Writes the variables for Docker Compose; existing passwords are kept."""
        old = _read_env(self.env_file) if self.env_file.exists() else {}
        env = {
            "OST_VERSION": self.version,
            "OST_SHA256": self.spec.sha256,
            "OST_IMAGE": f"{PREFIX}-osticket:{self.version}",
            "OST_PHP_IMAGE": self.spec.php_image,
            "OST_MARIADB_IMAGE": self.spec.mariadb_image,
            "OST_MAILPIT_IMAGE": self.spec.mailpit_image,
            "OST_WEB_PORT": str(self.spec.web_port),
            "OST_MAIL_PORT": str(self.spec.mail_port),
            "OST_BRIDGE_PATH": (bridge or bridge_path()).as_posix(),
            "OST_ADMIN_USER": "standadmin",
        }
        for name in SECRET_NAMES:
            env[name] = Secret(old.get(name) or secrets.token_urlsafe(24))
        text = "# Generated for a local test stand. Never use these values anywhere else.\n"
        text += "".join(f"{name}={value}\n" for name, value in env.items())
        self.env_file.parent.mkdir(parents=True, exist_ok=True)
        self.env_file.touch(mode=0o600)
        self.env_file.write_text(text, encoding="utf-8")
        return env

    def _compose(
        self, *arguments: str, timeout: int = COMMAND_TIMEOUT_S, stdin: Secret | None = None
    ) -> str:
        files = ["--file", str(HERE / "compose.yaml")]
        if self._tmpfs:
            files += ["--file", str(HERE / "compose.tmpfs.yaml")]
        return _run(
            ["docker", "compose", "--project-name", self.project]
            + ["--env-file", str(self.env_file), *files, *arguments],
            timeout=timeout,
            stdin=stdin,
        )


def _read_env(path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


SUITES = {"smoke": "test_smoke.py", "bridge": "bridge", "endpoints": "endpoints"}


def _suite(version: str, options: argparse.Namespace) -> bool:
    env = {**os.environ, "OST_STAND": version}
    env |= {"OST_TMPFS": str(int(options.tmpfs)), "OST_REPLACE": str(int(options.replace))}
    print(f"== osTicket {version}", flush=True)
    tests = str(HERE.parent / "tests/stand" / SUITES[options.command])
    # A skipped test is a failure here, too.
    guard = ["-p", "saf_testkit.allowed_skips", "--allowed-skips", "tests/allowed-skips.toml"]
    arguments = ["-m", "osticket_docker", "-v", "-rs", "--tb=short", *guard]
    command = [sys.executable, "-m", "pytest", *arguments, tests]
    return subprocess.run(command, env=env, cwd=HERE.parent, check=False).returncode == 0


def _in_the_way(found: Sequence[str], *, replace: bool) -> str:
    """Why a suite cannot start its stand; empty if it can."""
    runs = ", ".join(name for name in found if _RUN in name)
    if runs:  # it holds the ports, and ``--replace`` would not remove it
        return (
            f"stands of acceptance runs exist: {runs}. Wait for their end. If nobody uses them:"
            " python docker/stand.py down <version> --runs. This also deletes the usual stand of"
            " that version and its data"
        )
    if replace or not found:
        return ""
    return (
        f"stands exist already: {', '.join(found)}. The test would delete them and their data;"
        " use --replace if you want that"
    )


def _refuse_existing(versions: Sequence[str], options: argparse.Namespace) -> None:
    found = [name for version in versions for name in existing(version)]
    if why := _in_the_way(found, replace=options.replace):
        raise StandError(why)


def _run_suite(versions: Sequence[str], options: argparse.Namespace) -> int:
    _refuse_existing(versions, options)
    outcome = {version: _suite(version, options) for version in versions}
    for version, passed in outcome.items():
        print(f"{version}: {'passed' if passed else 'FAILED'}")
    return 0 if all(outcome.values()) else 1


def _run_endpoints(versions: Sequence[str], options: argparse.Namespace) -> int:
    """The shared suite on the emulator, then on each stand, and one table of both."""
    _refuse_existing(versions, options)  # before old results are deleted
    every = list(load_versions())
    for target in [f"emulator-{version}" for version in every] + list(versions):
        results.forget(target)
    tests = str(HERE.parent / "tests/emulator/test_every_endpoint.py")
    command = [sys.executable, "-m", "pytest", "-q", tests]
    print("== emulator", flush=True)
    emulated = subprocess.run(command, cwd=HERE.parent, check=False).returncode
    real = _run_suite(versions, options)
    print(results.table(results.read("operations"), every))
    return emulated or real


def version_of_the_week(versions: Sequence[str], day: date) -> str:
    """Another version each week, without a gap at the turn of the year."""
    monday_to_sunday = (day.toordinal() - 1) // 7
    return versions[monday_to_sunday % len(versions)]


def _run_weekly(versions: Sequence[str], options: argparse.Namespace) -> int:
    """Whether the emulator still behaves like osTicket with the real plugin."""
    needed = {"osticket-ai-bridge": "docs/openapi.yaml", "support-agent-core": "fixtures"}
    missing = [name for name, part in needed.items() if not (REPOSITORIES / name / part).exists()]
    if missing or bridge_path() == STUB:  # without them, tests are skipped and the run looks good
        wanted = ", ".join(missing) or "osticket-ai-bridge"
        raise StandError(f"missing next to this repository: {wanted}")
    chosen = [version_of_the_week(versions, datetime.now(UTC).date())]
    _refuse_existing(chosen, options)
    print(f"This week: osTicket {chosen[0]}", flush=True)
    failed = 0
    for command, run in (("endpoints", _run_endpoints), ("bridge", _run_suite)):
        # Each suite removes its own stand. One that is there now belongs to somebody else: the
        # suite refuses to start, and nothing is removed here.
        failed |= run(chosen, argparse.Namespace(**{**vars(options), "command": command}))
    return failed


def _up(versions: Sequence[str], options: argparse.Namespace) -> int:
    if len(versions) != 1:
        raise StandError("name one version; each stand needs up to 2 GB of memory")
    one = Stand(versions[0], tmpfs=options.tmpfs)
    one.up()
    print(f"osTicket {one.version}: {one.web_url}/scp/  mail: {one.mail_url}")
    print(f"Staff login: user and password are in {one.env_file}")
    return 0


def _down(versions: Sequence[str], options: argparse.Namespace) -> int:
    """The usual stand. With ``--runs`` also those of runs that were killed before they could remove
    them: Docker shows no difference between these and the stand of a run that still works."""
    for version in versions:
        runs = [name for name in existing(version) if _RUN in name]
        if runs and not options.runs:
            print(
                f"left alone, somebody may be using them: {', '.join(runs)}. If nobody does:"
                f" python docker/stand.py down {version} --runs"
            )
        for name in ["", *(runs if options.runs else [])]:
            Stand(version, tmpfs=options.tmpfs, run=name.partition(_RUN)[2]).down()
    return 0


def _list(versions: Sequence[str], options: argparse.Namespace) -> int:
    print("\n".join(versions))
    return 0


COMMANDS = {
    "list": _list,
    "up": _up,
    "down": _down,
    "smoke": _run_suite,
    "bridge": _run_suite,
    "endpoints": _run_endpoints,
    "weekly": _run_weekly,
}
#: These need no version.
FOR_ALL = ("list", "weekly")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local osTicket test stands")
    parser.add_argument("command", choices=tuple(COMMANDS))
    parser.add_argument("version", nargs="?", help="a version, or 'all'")
    parser.add_argument("--tmpfs", action="store_true", help="keep the database in memory")
    parser.add_argument("--replace", action="store_true", help="tests: delete an existing stand")
    parser.add_argument("--runs", action="store_true", help="down: also stands of killed runs")
    options = parser.parse_args(argv)
    try:
        if options.version is None and options.command not in FOR_ALL:
            raise StandError(f"name a version, or: {options.command} all")
        every = options.version in (None, "all")
        chosen = list(load_versions()) if every else [options.version]
        versions = [Stand(version).version for version in chosen]
        return COMMANDS[options.command](versions, options)
    except StandError as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
