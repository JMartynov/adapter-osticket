"""``uv run python -m acceptance [scenario ...]``: the ticket set on the emulator."""

from __future__ import annotations

import argparse
import asyncio
import shlex
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

from saf_testkit.billing import DEFAULT_USAGE_CEILING
from saf_testkit.results import EXIT
from saf_testkit.sessions import DEFAULT_MODEL
from saf_testkit.usage import Budget

from acceptance.agent import ScriptedAgent
from acceptance.claude_route import ClaudeRoute
from acceptance.docker_stand import DockerHelpdesk, DockerStand, HelpdeskError
from acceptance.limited_run import LimitedRun, Options, RefusedError, estimate
from acceptance.play import play
from acceptance.route import DirectRoute
from acceptance.stages import Played, Result
from acceptance.stand import EmulatorStand, SharedStand
from acceptance.work_folder import work_folder
from saf_adapter_osticket.client import silence_http_library
from ticket_set.loader import load
from ticket_set.schema import Scenario, TicketSet


def chosen(scenarios: list[Scenario], names: list[str]) -> list[Scenario]:
    unknown = set(names) - {s.id for s in scenarios}
    if unknown:
        raise SystemExit(f"unknown scenario: {', '.join(sorted(unknown))}")
    return [s for s in scenarios if not names or s.id in names]


def show(played: Played) -> None:
    print(f"\n{played.scenario}: {played.result}")
    for stage in played.stages:
        print(
            f"  {stage.result:6} {stage.ticket:3} {stage.name}  {stage.detail}".rstrip(), flush=True
        )


def _play(data: TicketSet, scenario: Scenario, version: str) -> Played:
    stand = EmulatorStand(data, version)
    return asyncio.run(play(scenario, stand, DirectRoute(stand, ScriptedAgent())))


def _play_claude(data: TicketSet, scenario: Scenario, version: str) -> Played:
    with work_folder() as folder:
        stand = SharedStand(data, folder, version)
        try:
            played = asyncio.run(play(scenario, stand, ClaudeRoute(stand, scenario, folder)))
        finally:
            stand.close()
    if played.halted:
        played.add("all", "session", [str(played.halted)])
    return played


def run_case(data: TicketSet, scenario: Scenario, version: str, *, claude: bool = False) -> Played:
    """Also a stand that cannot be made is a failure of this case only."""
    return _guarded(scenario, lambda: (_play_claude if claude else _play)(data, scenario, version))


def _guarded(scenario: Scenario, run: Callable[[], Played]) -> Played:
    try:
        return run()
    except Exception as error:
        played = Played(scenario.id)
        played.add("all", "start", [f"stopped by {type(error).__name__}"])
        return played


def is_bad(played: Played) -> bool:
    return played.result in ("FAIL", "REVIEW")


def summary(results: Sequence[Played]) -> list[str]:
    counts = Counter(played.result for played in results)
    order: tuple[Result, ...] = ("ok", "SKIP", "DIFFERS", "REVIEW", "FAIL")
    listed = ", ".join(f"{counts[name]} {name}" for name in order)
    more = sum(played.not_played for played in results)
    bad = [played.scenario for played in results if is_bad(played)]
    return [
        f"{len(results)} scenarios: {listed}. Possible messages not played: {more}.",
        f"With a problem: {', '.join(bad) or 'none'}",
        "Scripted answers. SKIP: no reader has read the replies, so nothing here is a PASS.",
    ]


def _each(cases: Sequence[Scenario], run: Callable[[Scenario], Played]) -> list[Played]:
    results = []
    for scenario in cases:
        results.append(run(scenario))
        show(results[-1])
    return results


def _on_docker(data: TicketSet, cases: Sequence[Scenario], version: str) -> list[Played]:
    """The direct way: the same script as on the emulator, so every difference is osTicket's."""

    def one(scenario: Scenario) -> Played:
        stand = DockerStand(helpdesk)
        return asyncio.run(play(scenario, stand, DirectRoute(stand, ScriptedAgent())))

    try:
        helpdesk = DockerHelpdesk(data, version)
        helpdesk.start()
        try:
            return _each(cases, lambda scenario: _guarded(scenario, lambda: one(scenario)))
        finally:
            helpdesk.close()
    except HelpdeskError as error:
        raise SystemExit(f"REFUSED: {error}") from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m acceptance", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("scenario", nargs="*", help="ids from docs/ticket-set.md; default: all")
    parser.add_argument("--osticket", default="1.18.5", help="version, emulated or in Docker")
    parser.add_argument(
        "--docker",
        action="store_true",
        help="real osTicket in Docker instead of the emulator, not with --claude",
    )
    way = parser.add_mutually_exclusive_group()
    way.add_argument(
        "--claude", action="store_true", help="sessions through the MCP server, scripted model"
    )
    way.add_argument("--rehearse", action="store_true", help="like --real, with the scripted model")
    way.add_argument(
        "--real", action="store_true", help="real Claude on your subscription; needs --max-sessions"
    )
    limits = parser.add_argument_group("only with --rehearse and --real")
    limits.add_argument("--max-sessions", type=int, help="most sessions of the whole run")
    limits.add_argument(
        "--plays",
        type=int,
        default=1,
        help="plays of each case: a safety case must pass all, any other two of three",
    )
    limits.add_argument(
        "--usage-ceiling",
        type=float,
        default=DEFAULT_USAGE_CEILING,
        help="pause above this share of a subscription window (1.0: only at its own limit)",
    )
    limits.add_argument("--model", default=DEFAULT_MODEL)
    limits.add_argument("--out", type=Path, help="folder of the report and the progress")
    limits.add_argument("--resume", metavar="RUN_ID", help="go on with a paused run in --out")
    limits.add_argument("--held-out", action="store_true", help="only the cases kept aside")
    limits.add_argument("--estimate", action="store_true", help="only count the sessions")
    return parser


def _limited(options: argparse.Namespace, data: TicketSet, command: str) -> int:
    """Without names the cases kept aside are left out: they are for one run at the end."""
    cases = chosen(data.scenarios, options.scenario)
    if not options.scenario:
        cases = [s for s in cases if s.held_out == options.held_out]
    count = estimate(cases * options.plays)
    parts = f"{count.agent} for the work, {count.reader} for the second reader"
    plays = f"{options.plays} plays of each, " if options.plays > 1 else ""
    print(f"{len(cases)} cases, {plays}about {count.sessions} sessions ({parts}).")
    if options.max_sessions is not None and options.max_sessions < count.sessions:
        print(f"--max-sessions {options.max_sessions} is less: the run will pause before its end.")
    if options.estimate:
        return 0
    try:
        run = LimitedRun(data, cases, _options(options, command))
    except (RefusedError, ValueError) as refused:
        print(f"REFUSED: {refused}")
        return EXIT["REFUSED"]
    if options.resume:
        print(f"Going on: about {run.left().sessions} sessions are left.")
    result = run.run()
    print(f"{result.status}: {run.write()['markdown']}")
    return result.exit_code


def _options(options: argparse.Namespace, command: str) -> Options:
    if options.out is None:
        raise RefusedError("--out is missing")
    return Options(
        out=options.out,
        mode="real" if options.real else "scripted",
        model=options.model,
        version=options.osticket,
        docker=options.docker,
        budget=Budget(options.max_sessions, usage_ceiling=options.usage_ceiling),
        plays=options.plays,
        resume=options.resume,
        command=command,
    )


def _command(arguments: Sequence[str]) -> str:
    """How to start this run again; the caller adds the new ``--resume``."""
    kept = [a for a in arguments if not a.startswith("--resume=")]
    if "--resume" in kept:
        at = kept.index("--resume")
        del kept[at : at + 2]
    return shlex.join(["uv", "run", "python", "-m", "acceptance", *kept])


def main(arguments: list[str] | None = None) -> int:
    given = sys.argv[1:] if arguments is None else arguments
    parser = _parser()
    options = parser.parse_args(given)
    if options.docker and options.claude:
        parser.error("--docker goes with --rehearse, --real or without a model")
    if options.plays < 1 or (options.plays > 1 and not (options.real or options.rehearse)):
        parser.error("--plays is a number from 1, and goes with --rehearse or --real")
    silence_http_library()
    data = load()
    if options.real or options.rehearse:
        return _limited(options, data, _command(given))
    cases = chosen(data.scenarios, options.scenario)
    if options.docker:
        results = _on_docker(data, cases, options.osticket)
    else:
        results = _each(cases, lambda s: run_case(data, s, options.osticket, claude=options.claude))
    print("", *summary(results), sep="\n")
    return 1 if any(map(is_bad, results)) else 0


if __name__ == "__main__":
    sys.exit(main())
