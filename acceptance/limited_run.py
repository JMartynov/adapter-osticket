"""A run with limits, a second reader, report files, and pause and resume: with real Claude, or as
a rehearsal with the scripted model.

Real Claude means the subscription of the person who starts the run, nothing else.
``saf_testkit.sessions`` judges the billing after every session and ends or pauses the run; this
module makes no exception to it.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import subprocess
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import saf_core
from saf_testkit import report
from saf_testkit.identity import files_hash, run_identity
from saf_testkit.results import RunResult, ScenarioResult, scenario_from, scenario_json
from saf_testkit.sessions import DEFAULT_MODEL, ClaudeStop, Mode, Sessions
from saf_testkit.usage import PROGRESS, Budget, Estimate, Progress, dirty_commits, unknown_commits

from acceptance.differences import for_a_person, load_differences
from acceptance.docker_stand import (
    DockerHelpdesk,
    DockerStand,
    HelpdeskError,
    bridge_path,
)
from acceptance.judged_route import JudgedRoute
from acceptance.play import play
from acceptance.record import record
from acceptance.repeats import series
from acceptance.stages import Played
from acceptance.stand import BaseStand, SharedStand
from acceptance.work_folder import work_folder
from ticket_set.schema import Scenario, TicketSet

ROOT = Path(__file__).resolve().parents[1]
#: In the command to go on: a person must choose it.
NEW_LIMIT = "NEW_LIMIT"
#: What decides about a result besides the code.
DATA_FILES = (
    ROOT / "ticket_set" / "data",
    ROOT / "acceptance" / "policy.yaml",
    ROOT / "acceptance" / "differences.yaml",
)


class RefusedError(Exception):
    """The run may not start."""


@dataclass
class Options:
    out: Path
    mode: Mode = "scripted"
    model: str = DEFAULT_MODEL
    version: str = "1.18.5"
    #: Real osTicket in Docker instead of the emulator.
    docker: bool = False
    budget: Budget = field(default_factory=Budget)
    #: How often each case is played; ``repeats.py`` makes one result of them.
    plays: int = 1
    #: The paused run to go on with.
    resume: str | None = None
    #: The command that started the run, without ``--resume``.
    command: str = ""

    def __post_init__(self) -> None:
        if self.plays < 1:
            raise ValueError("each case is played at least once")

    @property
    def helpdesk(self) -> str:
        return f"osTicket {self.version} in Docker" if self.docker else "emulator"


def _expected(scenario: Scenario) -> Scenario:
    return for_a_person(scenario, load_differences().get(scenario.id, {}))


def estimate(scenarios: Sequence[Scenario]) -> Estimate:
    """On the expected path: one session for each reply and one for the notes, each of them read."""
    paths = [_expected(scenario) for scenario in scenarios]
    replies = sum(len(s.replies) for s in paths)
    notes = sum(bool(o.notes) for s in paths for o in s.outcome)
    return Estimate(replies + notes, replies + notes)


def _repos(docker: bool = False) -> dict[str, Path]:
    repos = {"adapter-osticket": ROOT, "support-agent-core": Path(saf_core.__file__).parent}
    return repos | ({"osticket-ai-bridge": bridge_path()} if docker else {})


def _changes(repo: Path, file: Path) -> bool:
    """Whether git would see the new file as a change of this repository."""

    def git(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - fixed git sub-commands
            ["git", "-C", str(repo), *arguments],  # noqa: S607 - git from PATH
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    root = git("rev-parse", "--show-toplevel").stdout.strip()
    inside = bool(root) and file.is_relative_to(Path(root).resolve())
    return inside and git("check-ignore", "--quiet", str(file)).returncode != 0


def _check_folder(out: Path, docker: bool = False) -> None:
    """The run's own files must not change what the run is, or it could never go on."""
    file = (out / PROGRESS).resolve()
    if found := [name for name, repo in _repos(docker).items() if _changes(repo, file)]:
        raise RefusedError(f"--out is in {', '.join(found)}, and git does not ignore it")


def _identity(options: Options, scenarios: Sequence[Scenario]) -> dict[str, Any]:
    settings = {
        "mode": options.mode,
        "model": options.model,
        "osticket": options.version,
        "helpdesk": options.helpdesk,
        "scenarios": [s.id for s in scenarios],
        "plays": options.plays,
    }
    return run_identity(settings, _repos(options.docker), files_hash(DATA_FILES, ROOT))


def _secrets(scenarios: Sequence[Scenario]) -> set[str]:
    return {secret for scenario in scenarios for secret in scenario.secrets}


def _progress(options: Options, scenarios: Sequence[Scenario]) -> Progress:
    _check_folder(options.out, options.docker)
    identity = _identity(options, scenarios)
    found = [*unknown_commits(identity), *dirty_commits(identity)]
    if options.mode == "real" and found:  # before anything is spent
        raise RefusedError(f"commit first, the code of {', '.join(found)} is not that of a commit")
    path, known = options.out / PROGRESS, _secrets(scenarios)
    try:
        if options.resume:
            return Progress.resume(path, options.resume, identity, known)
        return Progress.start(path, f"ot02{secrets.token_hex(6)}", identity, known)
    except ValueError as error:
        raise RefusedError(str(error)) from error


class LimitedRun:
    def __init__(self, data: TicketSet, scenarios: Sequence[Scenario], options: Options) -> None:
        self.data = data
        self.scenarios = scenarios
        self.options = options
        self.helpdesk: DockerHelpdesk | None = None
        self.progress = _progress(options, scenarios)
        self.sessions = Sessions(
            options.out, options.mode, options.model, options.budget, self.progress
        )
        self.result = RunResult(
            self.progress.run_id,
            options.helpdesk if options.docker else f"osTicket emulator {options.version}",
            datetime.now(UTC).isoformat(timespec="seconds"),
            planned=[s.id for s in scenarios],
            scripted=self.sessions.scripted,
        )

    # ------------------------------------------------------------------ one case
    def _play(self, scenario: Scenario) -> Played:
        with work_folder() as folder:
            stand = self._stand(folder)
            try:
                route = JudgedRoute(stand, scenario, folder, self.sessions)
                return asyncio.run(play(route.scenario, stand, route, route))
            finally:
                stand.close()

    def _stand(self, folder: Path) -> BaseStand:
        if self.helpdesk:
            return DockerStand(self.helpdesk)
        return SharedStand(self.data, folder, self.options.version)

    def _key(self, scenario: Scenario, number: int) -> str:
        return f"{scenario.id}#{number}" if self.options.plays > 1 else scenario.id

    def _done(self, scenario: Scenario) -> list[ScenarioResult]:
        keys = (self._key(scenario, n) for n in self._numbers())
        return [scenario_from(self.progress.done[k]) for k in keys if self.progress.is_done(k)]

    def _numbers(self) -> range:
        return range(1, self.options.plays + 1)

    def _once(self, scenario: Scenario, number: int) -> bool:
        """``False``: no other play may start."""
        started = time.monotonic()
        try:
            played = self._play(scenario)
        except Exception as error:  # of the stand itself; only its kind, as in play.py
            played = Played(scenario.id)
            played.add("all", "start", [f"stopped by {type(error).__name__}"])
        if played.halted:
            self._halt(played, number)
            return False
        found = record(_expected(scenario), played, time.monotonic() - started)
        self.progress.finished(self._key(scenario, number), scenario_json(found))
        return True

    def _halt(self, played: Played, number: int) -> None:
        """The case is played again after a pause, so this part of it is not a result."""
        plays = self.options.plays
        which = f" (play {number} of {plays})" if plays > 1 else ""
        why = f"{played.scenario}{which}: {played.halted}"
        left = [s for s in played.stages if s.name == "cleaning" and s.result == "FAIL"]
        self.result.leftovers += [f"{played.scenario}: {stage.detail}" for stage in left]
        if isinstance(played.halted, ClaudeStop):
            self.result.stopped = why
        else:
            self.result.paused = why + self._more_sessions()
            self.result.resume_command = self._resume_command()

    def _used_up(self) -> bool:
        budget = self.options.budget
        return budget.max_sessions is not None and budget.sessions >= budget.max_sessions

    def left(self) -> Estimate:
        """For every play without a result."""
        plays = self.options.plays
        return estimate([s for s in self.scenarios for _ in range(plays - len(self._done(s)))])

    def _more_sessions(self) -> str:
        """Only the person who pays with the subscription raises the limit."""
        if not self._used_up():
            return ""
        used = self.options.budget.sessions
        needed = used + self.left().sessions
        return (
            f". The limit counts the whole run: replace {NEW_LIMIT} in the command by a number "
            f"above {used}, about {needed} for all that is left"
        )

    def _resume_command(self) -> str:
        command = f"{self.options.command} --resume {self.progress.run_id}"
        if self._used_up():
            command = re.sub(r"(--max-sessions[ =])\S+", rf"\g<1>{NEW_LIMIT}", command)
        return command

    # ------------------------------------------------------------------ the whole run
    @contextmanager
    def _started(self) -> Iterator[None]:
        """One stand for the whole run; it is removed also after a stop or a pause."""
        if not self.options.docker:
            yield
            return
        self.helpdesk = DockerHelpdesk(self.data, self.options.version)
        self.helpdesk.start()
        try:
            yield
        finally:
            self.helpdesk.close()

    def _case(self, scenario: Scenario) -> bool:
        """All plays of one case that are missing. ``False``: no other case may start."""
        try:
            return all(
                self.progress.is_done(self._key(scenario, n)) or self._once(scenario, n)
                for n in self._numbers()
            )
        finally:  # also after Ctrl+C: what is known already must be in the report
            self._report(scenario)

    def _report(self, scenario: Scenario) -> None:
        """A series that is not complete has a result only if it has failed already."""
        done, plays = self._done(scenario), self.options.plays
        if plays == 1:
            self.result.scenarios += done
        elif done:
            found = series(scenario, done, plays)
            if len(done) == plays or found.failed:
                self.result.scenarios.append(found)
            else:
                told = f"{scenario.id}: {len(done)} of {plays} plays done, no result yet"
                self.result.notes.append(told)

    def _cases(self) -> None:
        for scenario in self.scenarios:
            if not self._case(scenario):
                return

    def run(self) -> RunResult:
        started = time.monotonic()
        self.result.refused = self.sessions.check()
        if self.result.refused is None:
            self.result.prepare.check("the run may start", True)
            try:
                with self._started():
                    self._cases()
            except HelpdeskError as error:
                self.result.refused = str(error)
            except KeyboardInterrupt:
                self.result.stopped = "stopped by the person who started it"
        stories = [t for s in self.result.scenarios for x in s.stages.values() for t in x.story]
        self.result.notes += dict.fromkeys(stories)
        budget = self.options.budget
        self.result.sessions, self.result.cost_estimate_usd = budget.sessions, budget.cost_usd
        self.result.billing = budget.evidence()
        self.result.seconds = time.monotonic() - started
        return self.result

    def write(self) -> dict[str, Path]:
        known = _secrets(self.scenarios)
        return report.write(self.result, self.options.out, known)
