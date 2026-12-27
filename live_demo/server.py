"""``python -m live_demo.server``: the MCP server of the demo. The reading key of the demo's own,
short-lived osTicket is taken from the demo's folder; the key that may send is never there."""

from __future__ import annotations

import os
import sys

from saf_mcp_server import server

from live_demo.places import KEY, STATE
from saf_adapter_osticket.config import READING_KEY_ENV


def main() -> int:
    try:
        os.environ[READING_KEY_ENV] = (STATE / KEY).read_text(encoding="ascii")
    except OSError:
        print("The osTicket demo is not running.", file=sys.stderr)
        return 2
    return int(server.main(["--transport", "stdio", "--config", str(STATE / "saf.yaml")]))


if __name__ == "__main__":
    sys.exit(main())
