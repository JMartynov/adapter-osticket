"""docs/configuration.md and docs/cli.md name every setting, command and option of the code."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

from saf_adapter_osticket.config import CustomerReplySettings, EmulatorSettings, OsTicketSettings
from saf_adapter_osticket.emulator.sim_backend import SimSettings

ROOT = Path(__file__).parents[2]
CLI = (ROOT / "docs/cli.md").read_text("utf-8")
CONFIGURATION = (ROOT / "docs/configuration.md").read_text("utf-8")
MODELS = (OsTicketSettings, CustomerReplySettings, EmulatorSettings, SimSettings)
COMMANDS = {
    "`python -m saf_adapter_osticket.emulator`": ("-m", "saf_adapter_osticket.emulator", "seed"),
    "`start_demo.py`": ("-m", "live_demo"),
    "`docker/stand.py`": ("docker/stand.py",),
    "`python -m acceptance`": ("-m", "acceptance"),
    "`python -m acceptance.search_questions`": ("-m", "acceptance.search_questions"),
    "`python -m ticket_set.review_form`": ("-m", "ticket_set.review_form"),
}
#: Handled before argparse, so ``--help`` does not show it.
BEFORE_ARGPARSE = {"`python -m acceptance.search_questions`": {"--docker"}}


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.__name__)
def test_every_setting_is_described(model: type[BaseModel]) -> None:
    missing = [n for n in model.model_fields if not re.search(rf"`([\w.]+\.)?{n}`", CONFIGURATION)]
    assert not missing


@pytest.mark.parametrize("title", COMMANDS)
def test_every_option_is_described(title: str) -> None:
    command = [sys.executable, *COMMANDS[title], "--help"]
    shown = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout
    section = re.split(r"\n#{2,3} ", CLI.split(f"# {title}\n", 1)[1])[0]
    options = set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", shown)) - {"--help"}
    options |= BEFORE_ARGPARSE.get(title, set())
    described = set(re.findall(r"^\| `(--[a-z-]+)`", section, re.M))
    assert options == described, "docs/cli.md and the program name different options"
