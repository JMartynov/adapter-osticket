import sys
from pathlib import Path

from saf_testkit.guided.app import main

from live_demo.desk import OsTicketDesk
from saf_adapter_osticket.client import silence_http_library

REPORTS = Path(__file__).resolve().parents[1] / "state" / "acceptance"

if __name__ == "__main__":
    silence_http_library()
    sys.exit(main(OsTicketDesk, REPORTS))
