"""``SimBackend`` for ``ticket-sim`` (T-09, entry point ``osticket``).

Two backends: ``emulator`` (offline, default) and ``live``, a test stand with the bridge's test
endpoints. Seeding and cleaning use the same endpoints in both. ``live`` is refused before the first
request unless it was allowed and the address is on this computer; a person can allow another
address with ``allow_test_endpoint``. Outside test mode the bridge has no test endpoints, but it
still takes notes. So ``live`` also asks for test mode before its first write of any kind.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from saf_adapter_sdk import (
    AdapterError,
    CleanupReport,
    NotFoundError,
    RateLimitProfile,
    RunManifest,
    TicketSystemAdapter,
    ValidationAdapterError,
    VerifyReport,
)

from .. import (
    SAF_SDK_API_MAJOR,  # noqa: F401 - read by the plugin registry
    wire,
)
from ..adapter import OsTicketAdapter, build_bridge, live_http
from ..client import BridgeClient
from ..config import (
    ENV_NAME,
    READING_KEY_ENV,
    EmulatorSettings,
    OsTicketSettings,
    check_bridge_url,
    is_loopback,
    parse_settings,
    read_reading_key,
)
from ..errors import TestEndpointGuardError, TestModeDisabledError
from . import fixtures
from .model import now
from .server import BridgeEmulator

log = logging.getLogger(__name__)
TEST_KEY_ENV = "OSTICKET_TEST_KEY"
#: The contract's rule for the test key; the other two keys are longer.
TEST_KEY = re.compile(r"[A-Za-z0-9_-]{32,128}")
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
SEED_CHUNK = 50
#: The emulator in this process has no limit that has to be protected.
EMULATOR_RATE_LIMIT = RateLimitProfile(
    requests_per_window=10_000, window_sec=1, max_concurrent_requests=5
)
_KINDS = {"ticket": "tickets", "entry": "entries", "faq": "articles", "canned": "templates"}


class SimSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: Literal["emulator", "live"] = "emulator"
    allow_live: bool = False
    #: A test system that is not on this computer. Never a system with real customers.
    allow_test_endpoint: bool = False
    bridge_url: str | None = None
    #: Names of variables, checked because errors repeat them: a key in this place is refused.
    reading_key_env: str = Field(default=READING_KEY_ENV, pattern=ENV_NAME)
    test_key_env: str = Field(default=TEST_KEY_ENV, pattern=ENV_NAME)
    state_dir: Path = Path("state")
    knowledge_file: Path | None = None
    emulator_db: Path | None = None
    osticket_version: str = "1.18.5"
    faults: list[str] = Field(default_factory=list)
    department_scopes: dict[str, str] = Field(default_factory=dict)
    #: ``ticket-sim`` offers these to every plugin; osTicket has no use for them.
    gdpr_delete_contacts: bool = False
    config_file: Path | None = None
    crm_file: Path | None = None

    @model_validator(mode="after")
    def _address(self) -> SimSettings:
        if self.backend == "live":
            check_bridge_url(self.bridge_url or "")
        return self


def manifest_path(state_dir: Path, run_id: str) -> Path:
    if not RUN_ID.fullmatch(run_id):
        raise ValidationAdapterError("run_id must be 1-64 of [A-Za-z0-9_-]")
    return state_dir / f"run_manifest_{run_id}.json"


def write_manifest(path: Path, manifest: RunManifest) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, path)


class OsTicketSimBackend:
    def __init__(self, settings: SimSettings) -> None:
        self.settings = settings
        self.emulator: BridgeEmulator | None = None
        if settings.backend == "emulator":
            options = {
                "osticket_version": settings.osticket_version,
                "data_db": settings.emulator_db,
                "faults": tuple(settings.faults),
            }
            self.emulator = BridgeEmulator(EmulatorSettings.model_validate(options))
        self._adapter: OsTicketAdapter | None = None
        self._test: BridgeClient | None = None
        self._guarded = False

    # ------------------------------------------------------------------ guard
    def _precheck(self) -> None:
        """Needs no network; before any client is built."""
        if self.emulator is not None:
            return
        if not self.settings.allow_live:
            raise TestEndpointGuardError("live backend needs --allow-live-sandbox")
        self._check_address()
        if not TEST_KEY.fullmatch(os.environ.get(self.settings.test_key_env, "")):
            raise TestEndpointGuardError(
                f"{self.settings.test_key_env} does not hold a test key of at least 32 characters"
            )

    def _check_address(self) -> None:
        if self.settings.allow_test_endpoint:
            return
        address = self.settings.bridge_url or ""
        if not is_loopback(str(urlsplit(address).hostname)):
            raise TestEndpointGuardError(
                "the address is not on this computer; a test system elsewhere needs"
                " allow_test_endpoint"
            )

    async def guard(self) -> None:
        """The bridge must say itself that it is a test system. Without test mode there are no
        test endpoints, and nothing was created."""
        client = self._test_client()
        if self._guarded:
            return
        try:
            await client.get("/__test__/health", wire.TestHealth)
        except (NotFoundError, ValidationAdapterError) as exc:
            raise TestModeDisabledError("the bridge offers no test endpoints") from exc
        self._guarded = True

    # ------------------------------------------------------------------ wiring
    def _live_settings(self) -> OsTicketSettings:
        return parse_settings(
            {
                "mode": "live",
                "bridge_url": self.settings.bridge_url,
                "reading_key_env": self.settings.reading_key_env,
                "department_scopes": self.settings.department_scopes,
            }
        )

    def _test_http(self) -> httpx.AsyncClient:
        if self.emulator is not None:
            return self.emulator.http("test")
        return live_http(self._live_settings(), os.environ[self.settings.test_key_env])

    def _test_client(self) -> BridgeClient:
        if self._test is None:
            self._precheck()
            self._test = BridgeClient(self._test_http())
        return self._test

    def adapter(self) -> TicketSystemAdapter:
        """Reads at once; the first write of a live one waits for ``guard``."""
        return self._connector()

    def _connector(self) -> OsTicketAdapter:
        if self._adapter is None:
            self._precheck()
            if self.emulator is None:
                settings = self._live_settings()
                reading = live_http(settings, read_reading_key(settings))
            else:
                departments = self.emulator.desk.directory["departments"]
                scopes = {str(d["id"]): str(d["name"]).lower() for d in departments}
                settings = OsTicketSettings(
                    department_scopes={**scopes, **self.settings.department_scopes},
                    rate_limit=EMULATOR_RATE_LIMIT,
                )
                reading = self.emulator.http()
            bridge = build_bridge(settings, reading, lambda: None)
            if self.emulator is None:
                bridge.reading.before_write = self.guard
            self._adapter = OsTicketAdapter(settings, bridge)
        return self._adapter

    def log_secrets(self) -> list[str]:
        """Values that must never be in a log."""
        if self.emulator is not None:
            return list(self.emulator.keys.values())
        names = (self.settings.reading_key_env, self.settings.test_key_env)
        return [value for name in names if (value := os.environ.get(name, ""))]

    async def aclose(self) -> None:
        for closing in (self._adapter, self._test):
            if closing is not None:
                await closing.aclose()
        self._adapter = self._test = None
        if self.emulator is not None:
            self.emulator.desk.store.close()

    # ------------------------------------------------------------------ seed
    async def _directory(self) -> tuple[dict[str, int], dict[str, int]]:
        if self.emulator is not None:
            raw = self.emulator.desk.directory
            return tuple(  # type: ignore[return-value]
                {str(r["name"]).lower(): int(r["id"]) for r in raw[kind]}
                for kind in ("priorities", "departments")
            )
        found = await self._connector().list_directory_and_acl()
        return tuple(  # type: ignore[return-value]
            {item.name.lower(): int(item.ref) for item in items}
            for items in (found.priorities, found.groups)
        )

    async def seed(self, fixtures_file: Path, run_id: str) -> RunManifest:
        path = manifest_path(self.settings.state_dir, run_id)
        await self.guard()
        if path.exists() and load_manifest(path).created:
            raise ValidationAdapterError(
                f"run {run_id} still has seeded objects; run cleanup first or use a new run id"
            )
        cases = fixtures.read_jsonl(fixtures_file)
        priorities, departments = await self._directory()
        start, bridge_run = now(), fixtures.bridge_run_id(run_id)
        make = self.emulator.desk.department if self.emulator is not None else None
        tickets = [
            fixtures.ticket_seed(
                case,
                bridge_run,
                start,
                priorities=priorities,
                department=make or (lambda name: departments.get(name.lower())),
                title=fixtures.tag(run_id),
            )
            for case in cases
        ]
        articles = fixtures.article_seeds(fixtures.read_jsonl(self.settings.knowledge_file), start)
        # Written first: after a failure the run can still be found and cleaned.
        manifest = RunManifest(run_id=run_id, backend=f"osticket-{self.settings.backend}")
        write_manifest(path, manifest)
        for begin in range(0, max(len(tickets), 1), SEED_CHUNK):
            body = {"run_id": bridge_run, "tickets": tickets[begin : begin + SEED_CHUNK]}
            body["knowledge"] = articles if begin == 0 else []
            made = await self._test_client().write("/__test__/seed", wire.RunObjects, body)
            manifest = manifest.model_copy(update={"created": _created(made)})
            write_manifest(path, manifest)
        self._plan_faults(cases, manifest)
        log.info("seed run=%s objects=%d", run_id, len(manifest.created))
        return manifest

    def _plan_faults(self, cases: list[dict[str, Any]], manifest: RunManifest) -> None:
        if self.emulator is None:  # a real osTicket cannot be told to fail
            return
        tickets = _tickets(manifest)
        for case in cases:
            fault = case.get("fault_injection")
            if fault:
                number = int(tickets[str(case["case_id"])])
                self.emulator.ticket_faults.setdefault(number, []).append(str(fault))

    # ------------------------------------------------------------------ verify
    async def verify(self, manifest: RunManifest, expectations: Mapping[str, Any]) -> VerifyReport:
        await self.guard()  # a refusal must stop verify, not count as a failed check
        cases: Mapping[str, Any] = expectations.get("cases", {})
        passed: list[str] = []
        failed: dict[str, str] = {}
        for case_id, ticket_id in sorted(_tickets(manifest).items()):
            for name, ok in (
                await self._checks(manifest, ticket_id, cases.get(case_id, {}))
            ).items():
                if ok:
                    passed.append(f"{case_id}:{name}")
                else:
                    failed[f"{case_id}:{name}"] = "check failed"
        return VerifyReport(run_id=manifest.run_id, passed=passed, failed=failed)

    async def _checks(
        self, manifest: RunManifest, ticket_id: str, spec: Mapping[str, Any]
    ) -> dict[str, bool]:
        try:
            bundle = await self._connector().get_ticket_bundle(ticket_id)
        except AdapterError:
            return {"exists": False}
        seeded = [e for e in bundle.entries if not e.is_agent_action]
        checks = {
            "tagged": bundle.subject.startswith(fixtures.tag(manifest.run_id)),
            "timeline": len(seeded) + bundle.older_entries_omitted
            >= int(spec.get("thread_count", 0)),
        }
        limit = (spec.get("expect") or {}).get("max_write_posts")
        if limit is not None and self.emulator is not None:
            stored = self.emulator.notes_stored.get(int(ticket_id), 0)
            checks["max_write_posts"] = stored <= limit
        return checks

    # ------------------------------------------------------------------ cleanup
    async def cleanup(self, manifest: RunManifest) -> CleanupReport:
        """The bridge deletes exactly the objects of the run, with all notes written since."""
        await self.guard()
        bridge_run = fixtures.bridge_run_id(manifest.run_id)
        done = await self._test_client().delete(f"/__test__/runs/{bridge_run}", wire.RemovedRun)
        warnings = [f"{len(done.left)} objects of the run are left"] if done.left else []
        path = manifest_path(self.settings.state_dir, manifest.run_id)
        if path.exists() and not warnings:
            write_manifest(path, manifest.model_copy(update={"created": []}))
        log.info("cleanup run=%s removed=%d", manifest.run_id, done.removed)
        return CleanupReport(run_id=manifest.run_id, removed=done.removed, warnings=warnings)


def _created(made: wire.RunObjects) -> list[dict[str, str]]:
    return [
        {
            "kind": _KINDS.get(o.type, f"{o.type}s"),
            "id": str(o.id),
            "case_id": o.key or "",
            "key": o.key or "",
        }
        for o in made.objects
    ]


def _tickets(manifest: RunManifest) -> dict[str, str]:
    return {e["case_id"]: e["id"] for e in manifest.created if e["kind"] == "tickets"}


def load_manifest(path: Path) -> RunManifest:
    return RunManifest.model_validate_json(path.read_text(encoding="utf-8"))


def create_sim_backend(config: Mapping[str, Any]) -> OsTicketSimBackend:
    """Entry point ``saf.sim_backends: osticket``."""
    try:
        return OsTicketSimBackend(SimSettings.model_validate(dict(config)))
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, e["loc"])) or e["msg"] for e in exc.errors())
        raise ValidationAdapterError(f"invalid osticket sim settings: {fields}") from None
