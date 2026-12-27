"""The guided demo on a real osTicket: ``python start_demo.py`` (Windows, macOS or Linux).

    python start_demo.py                 the demo with a menu
    python start_demo.py --tickets all   with other tickets; --list shows the sets
    python start_demo.py --load          sends the tickets and reads them, no Claude
    python start_demo.py --check         smoke tests only, changes nothing
    python start_demo.py --acceptance    plays all scenes with a real Claude and a judge
    python start_demo.py --cleanup       removes what an interrupted demo has left

Needs uv, Docker and Claude Code. See docs/live-demo.md.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def find_uv() -> str | None:
    """On the PATH, or where installers put it."""
    name = "uv.exe" if sys.platform == "win32" else "uv"
    user = f"{'nt' if sys.platform == 'win32' else 'posix'}_user"
    places = [Path(sysconfig.get_path("scripts", user)), Path.home() / ".local" / "bin"]
    found = [str(place / name) for place in places if (place / name).is_file()]
    return shutil.which("uv") or next(iter(found), None)


def main() -> int:
    uv = find_uv()
    if uv is None:
        print("The program 'uv' was not found. Install it: https://docs.astral.sh/uv/")
        return 1
    command = [uv, "run", "python", "-m", "live_demo", *sys.argv[1:]]
    demo = subprocess.Popen(command, cwd=ROOT)  # noqa: S603 - uv and this repository
    while True:
        try:
            return demo.wait()
        except KeyboardInterrupt:  # the demo got it, too, and cleans up: wait for that
            continue


if __name__ == "__main__":
    sys.exit(main())
