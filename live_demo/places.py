"""Where the demo keeps its files (ignored by git, removed at its end)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state" / "live_demo"
#: Which osTicket stand is running.
STAND = "stand.json"
KEY = "reading.key"
