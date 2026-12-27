"""A connector wired to an emulator in this process, with made-up tickets only."""

from __future__ import annotations

import base64
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import httpx
import pytest

from saf_adapter_osticket.adapter import OsTicketAdapter
from saf_adapter_osticket.bridge import Bridge
from saf_adapter_osticket.client import BridgeClient
from saf_adapter_osticket.config import EmulatorSettings, OsTicketSettings
from saf_adapter_osticket.emulator import requests
from saf_adapter_osticket.emulator.model import now, stamp
from saf_adapter_osticket.emulator.server import BridgeEmulator
from saf_adapter_osticket.emulator.test_endpoints import TestEndpoints

ROOT = Path(__file__).resolve().parents[1]
CORE_FIXTURES = ROOT.parent / "support-agent-core" / "fixtures"
BRIDGE_DOCS = Path(os.environ.get("SAF_BRIDGE_DOCS") or ROOT.parent / "osticket-ai-bridge" / "docs")
#: Set in CI when the documents are checked out: missing documents are then a failure, not a skip.
DOCS_REQUIRED = os.environ.get("SAF_REQUIRE_BRIDGE_DOCS") == "1"
VERSIONS = ("1.18.5", "1.17.9", "1.18.1", "1.16.6")
ALL_FIELDS = ("status", "priority", "department", "team")
FILE = b"synthetic log line\n" * 4000
RUN = "run00001"


def seed_ticket(key: str, **values: Any) -> requests.SeedTicket:
    return requests.SeedTicket.model_validate(
        {
            "key": key,
            "subject": f"Synthetic question {key}",
            "customer": {
                "email": f"customer-a@{RUN}.example.test",
                "name": "Synthetic Customer",
                "organization": "Synthetic Company",
            },
            "created_at": stamp(now()),
            "entries": [
                {"kind": "client", "body": "It does not start.", "created_at": stamp(now())}
            ],
            **values,
        }
    )


def file(name: str = "log.txt", content: bytes = FILE) -> dict[str, str]:
    encoded = base64.b64encode(content).decode()
    return {"filename": name, "mime": "text/plain", "content_base64": encoded}


def emulator_with(**settings: Any) -> BridgeEmulator:
    return BridgeEmulator(EmulatorSettings.model_validate(settings))


def need_bridge_docs() -> None:
    """For test files that read the contract of osticket-ai-bridge."""
    if (BRIDGE_DOCS / "openapi.yaml").is_file():
        return
    missing = f"contract tests not run: no openapi.yaml of osticket-ai-bridge in {BRIDGE_DOCS}"
    if DOCS_REQUIRED:
        pytest.fail(missing, pytrace=False)
    pytest.skip(missing, allow_module_level=True)


@dataclass
class Wired:
    emulator: BridgeEmulator
    adapter: OsTicketAdapter
    ticket: str
    sleeps: list[float] = field(default_factory=list)

    @property
    def row(self) -> dict[str, Any]:
        return self.emulator.desk.store.rows["ticket"][int(self.ticket)]

    def add(self, key: str, **values: Any) -> str:
        return str(TestEndpoints(self.emulator.desk).add_ticket(seed_ticket(key, **values), RUN))

    def posts(self, ending: str) -> int:
        return sum(m == "POST" and p.endswith(ending) for m, p, _ in self.emulator.requests)


@dataclass
class Options:
    """What a test can set besides the connector's own settings."""

    version: str = "1.18.5"
    apply_fields: Iterable[str] = ()
    bridge_fields: Iterable[str] = ()
    replies: bool = False
    action_key: bool = True
    test_mode: bool = True
    transport: Callable[[BridgeEmulator, str], httpx.AsyncClient] = BridgeEmulator.http


def wire(faults: Iterable[str] = (), **given: Any) -> Wired:
    """``given``: fields of ``Options``; everything else is a setting of the connector."""
    names = {f.name for f in fields(Options)}
    options = Options(**{n: v for n, v in given.items() if n in names})
    settings = {n: v for n, v in given.items() if n not in names}
    emulator = emulator_with(
        osticket_version=options.version,
        faults=tuple(faults),
        apply_fields=tuple(options.bridge_fields),
        customer_replies=options.replies,
        hold_field=options.replies,
        test_mode=options.test_mode,
    )
    if options.replies:
        settings.setdefault("customer_replies", {"test_recipients": ["1"]})
    config = OsTicketSettings.model_validate(
        {"apply_fields": tuple(options.apply_fields), **settings}
    )
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def client(key: str) -> BridgeClient:
        return BridgeClient(options.transport(emulator, key), sleep=sleep)

    bridge = Bridge(client("reading"), lambda: client("action") if options.action_key else None)
    wired = Wired(emulator, OsTicketAdapter(config, bridge), "", sleeps)
    wired.ticket = wired.add("first")
    return wired
