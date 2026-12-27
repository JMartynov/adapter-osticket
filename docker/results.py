"""One table for the shared endpoint suite: endpoint by target (OT-05).

    python docker/results.py      # prints the results of the last runs

Every endpoint has a value for every target. What did not run says so; nothing is left out."""

from __future__ import annotations

import json
import os
import sys
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
FOLDER = HERE / ".run" / "results"
Results = Mapping[str, Mapping[str, Any]]


def folder() -> Path:
    return Path(os.environ.get("OST_RESULTS") or FOLDER)


def note(target: str, operation: str, result: Mapping[str, Any]) -> None:
    path = folder() / f"{target}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(read(target) | {operation: dict(result)}, indent=1), "utf-8")


def read(target: str) -> dict[str, Any]:
    path = folder() / f"{target}.json"
    found: dict[str, Any] = json.loads(path.read_text("utf-8")) if path.is_file() else {}
    return found


def forget(target: str) -> None:
    (folder() / f"{target}.json").unlink(missing_ok=True)


def _cell(found: Sequence[Mapping[str, Any] | None]) -> str:
    """The emulator has one result for each version it imitates."""
    if any(result is None for result in found):
        return "not run"
    if not all(result["passed"] for result in found if result):
        return "FAILED"
    checks = {str(result["checks"]) for result in found if result}
    return f"passed ({'/'.join(sorted(checks))})"


def table(operations: Results, versions: Sequence[str]) -> str:
    emulated = [read(f"emulator-{version}") for version in versions]
    real = [read(version) for version in versions]
    lines = [
        "| " + " | ".join(["Endpoint", "Emulator", *versions]) + " |",
        "| " + " | ".join(["---"] * (len(versions) + 2)) + " |",
    ]
    for operation, row in operations.items():
        cells = [_cell([one.get(operation) for one in emulated])]
        cells += [_cell([one.get(operation)]) for one in real]
        lines.append(f"| `{row['address']}` | {' | '.join(cells)} |")
    lines += ["", "In brackets: answers compared or checked, among them the refusals."]
    return "\n".join(lines)


def main() -> int:
    versions = list(tomllib.loads((HERE / "versions.toml").read_text("utf-8"))["versions"])
    operations = read("operations")
    if not operations:
        print("no results yet; run: python docker/stand.py endpoints all", file=sys.stderr)
        return 1
    print(table(operations, versions))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
