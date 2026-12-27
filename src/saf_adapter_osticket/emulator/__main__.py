"""``python -m saf_adapter_osticket.emulator``: made-up tickets for the quick start with Claude.

``seed`` fills an emulator that keeps its state in a folder and writes ``saf.yaml`` for
``saf-mcp-server``; ``list`` shows the tickets again. Only a new or empty folder, or one that this
command made, is written to.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from saf_adapter_sdk import AdapterError
from saf_adapter_sdk.samples import ARTICLES, TICKETS, sample_file

from .sim_backend import EMULATOR_RATE_LIMIT, create_sim_backend, load_manifest, manifest_path

RUN_ID = "quickstart"
CONFIG, DATA, SERVER_DATA = "saf.yaml", "emulator.sqlite", "saf_mcp.sqlite"
#: The emulator's statuses, for the support chat.
STAGES = {"1": "waiting_on_us", "2": "closing", "3": "closing", "4": "closing"}


class _UserError(Exception):
    pass


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m saf_adapter_osticket.emulator")
    commands = parser.add_subparsers(dest="command", required=True)
    seed = commands.add_parser("seed", help="make tickets and saf.yaml for Claude")
    for command in (seed, commands.add_parser("list", help="show the tickets again")):
        command.add_argument("--dir", type=Path, default=Path(".saf-demo"), help="folder")
    seed.add_argument("--fixtures", type=Path, default=sample_file(TICKETS))
    seed.add_argument("--knowledge", type=Path, default=sample_file(ARTICLES))
    seed.add_argument("--reset", action="store_true", help="delete the demo data and start again")
    return parser


def _owned(folder: Path) -> list[Path]:
    databases = [f"{name}{end}" for name in (DATA, SERVER_DATA) for end in ("", "-wal", "-shm")]
    return [folder / name for name in (*databases, CONFIG, manifest_path(Path(), RUN_ID).name)]


def _empty(folder: Path, reset: bool) -> None:
    if not manifest_path(folder, RUN_ID).is_file():
        raise _UserError(f"{folder} is not empty and was not made by this command")
    if not reset:
        raise _UserError("already seeded: use 'list', or 'seed --reset' to start again")
    # The manifest last: until then the folder is still known as ours.
    for path in _owned(folder):
        path.unlink(missing_ok=True)


def _prepare(folder: Path, reset: bool) -> None:
    if folder.exists() and not folder.is_dir():
        raise _UserError(f"{folder} is not a folder")
    if folder.exists() and any(folder.iterdir()):
        _empty(folder, reset)
    folder.mkdir(parents=True, exist_ok=True)


async def _fill(folder: Path, fixtures: Path, knowledge: Path) -> None:
    backend = create_sim_backend(
        {"state_dir": folder, "emulator_db": folder / DATA, "knowledge_file": knowledge}
    )
    try:
        await backend.seed(fixtures, RUN_ID)
    finally:
        await backend.aclose()


def _config(folder: Path) -> dict[str, Any]:
    settings = {
        "mode": "emulator",
        "rate_limit": EMULATOR_RATE_LIMIT.model_dump(mode="json"),
        "emulator": {"data_db": (folder / DATA).as_posix()},
    }
    return {
        "adapter": {"plugin": "osticket", "settings": settings},
        "core": {"knowledge_visibility": "internal"},
        "mcp": {
            "tenant_id": "demo",
            "acl_scopes": ["support", "all", "osticket-internal"],
            "staff_ref": "engineer_1",
            "database": SERVER_DATA,
            "ticket_search": {"enabled": True},
            "support_chat": {"stages": STAGES},
        },
    }


def _seed(folder: Path, args: argparse.Namespace) -> None:
    files = [path.resolve() for path in (args.fixtures, args.knowledge)]
    for path in files:
        if not path.is_file():
            raise _UserError(f"file not found: {path}")
    _prepare(folder, args.reset)
    asyncio.run(_fill(folder, *files))
    # JSON is valid YAML, so no other package is needed here.
    text = json.dumps(_config(folder), indent=2)
    (folder / CONFIG).write_text(f"# Made-up data only, no keys.\n{text}\n", encoding="utf-8")


def _tickets(folder: Path) -> list[str]:
    manifest = manifest_path(folder, RUN_ID)
    if not manifest.is_file() or not (folder / CONFIG).is_file():
        raise _UserError(f"{folder} is not seeded")
    made = load_manifest(manifest).created
    return [f"{e['id']:>9}  {e['case_id']}" for e in made if e["kind"] == "tickets"]


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    folder = args.dir.resolve()
    try:
        if args.command == "seed":
            _seed(folder, args)
        print("\n".join(["ticket id  case", *_tickets(folder)]))
    except (_UserError, AdapterError, OSError) as exc:
        print(f"osTicket emulator: {exc}", file=sys.stderr)
        return 2
    print(f"\nMCP server: saf-mcp-server --config {(folder / CONFIG).as_posix()}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
