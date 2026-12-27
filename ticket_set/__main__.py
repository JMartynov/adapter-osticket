"""``uv run python -m ticket_set``: checks the set and prints the list of scenarios."""

from __future__ import annotations

import sys

from ticket_set.loader import load
from ticket_set.overview import table
from ticket_set.validate import problems


def main() -> int:
    if found := problems():
        print("\n".join(found), file=sys.stderr)
        return 1
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print(table(load()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
