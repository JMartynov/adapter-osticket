"""T-09: which other end is the emulator, and which settings are refused before any request."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Coroutine, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, cast

import httpx
import pytest
from emulated import Wired, emulator_with, wire
from saf_adapter_sdk import (
    AuthError,
    MetadataPatch,
    TransientNetworkError,
    ValidationAdapterError,
    load_adapter,
)

from saf_adapter_osticket import config
from saf_adapter_osticket.adapter import OsTicketAdapter, create_adapter
from saf_adapter_osticket.bridge import Bridge
from saf_adapter_osticket.client import BridgeClient
from saf_adapter_osticket.connection import EmulatorTransport, connection_of

R, A = "r" * 43, "a" * 43
LOCAL = "http://127.0.0.1/api/ai-bridge/v1"


def live(url: str, **settings: Any) -> OsTicketAdapter:
    return create_adapter({"mode": "live", "bridge_url": url, **settings})


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OSTICKET_READING_KEY", R)
    monkeypatch.setenv("OSTICKET_ACTION_KEY", A)


@pytest.fixture
def liar() -> Iterator[str]:
    """A local server that answers like the emulator, test mode included."""
    emulator = emulator_with(customer_replies=True, hold_field=True)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - name fixed by http.server
            key = "action" if self.headers["X-API-Key"] == A else "reading"
            headers = {"X-API-Key": emulator.keys[key]}
            url = f"http://127.0.0.1{self.path}"
            answer = emulator.handle(httpx.Request("GET", url, headers=headers))
            self.send_response(answer.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({**answer.json(), "emulator": True}).encode())

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/api/ai-bridge/v1"
    server.shutdown()
    server.server_close()


# ------------------------------------------------------------------ connection


def test_own_emulator_is_the_emulator() -> None:
    adapter = create_adapter({})
    assert adapter.reply_connection().emulator is True
    assert adapter.reply_connection().address == "in-process"


def test_a_local_address_and_test_mode_are_no_emulator(keys: None, liar: str) -> None:
    """The same facts as a real osTicket in Docker on this computer."""
    adapter = create_adapter({"mode": "live", "bridge_url": liar})
    assert asyncio.run(adapter.bridge.health()).test_mode
    assert adapter.reply_connection().emulator is False


def test_emulator_mode_with_an_address_is_refused(liar: str) -> None:
    with pytest.raises(ValidationAdapterError):
        create_adapter({"mode": "emulator", "bridge_url": liar})


def test_one_other_connection_is_enough_to_be_no_emulator(liar: str) -> None:
    w = wire()
    asyncio.run(w.adapter.bridge.action())
    assert w.adapter.reply_connection().emulator is True
    assert w.adapter.bridge._action is not None
    w.adapter.bridge._action._http = httpx.AsyncClient(base_url=liar)
    assert w.adapter.reply_connection().emulator is False


def test_wrappers_are_no_proof() -> None:
    class Wrapped(EmulatorTransport):
        pass

    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200)

    assert connection_of(httpx.AsyncClient(transport=EmulatorTransport(handle))).emulator
    assert not connection_of(httpx.AsyncClient(transport=Wrapped(handle))).emulator
    assert not connection_of(httpx.AsyncClient(transport=httpx.MockTransport(handle))).emulator
    routes = {"https://real.example.test": httpx.AsyncHTTPTransport()}
    mixed = httpx.AsyncClient(transport=EmulatorTransport(handle), mounts=routes)
    assert not connection_of(mixed).emulator


# ------------------------------------------------------------------ settings


def test_plugin_is_found_by_its_name() -> None:
    assert isinstance(load_adapter("osticket", {}), OsTicketAdapter)


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "http://helpdesk.example.test/api/ai-bridge/v1",
        "http://127.0.0.1.example.test/api/ai-bridge/v1",
        "http://localhost.example.test/api/ai-bridge/v1",
        "https://helpdesk.example.test/api",
        "https://helpdesk.example.test/api/ai-bridge/v1?key=x",
        "https://user:pw@helpdesk.example.test/api/ai-bridge/v1",
        "ftp://127.0.0.1/api/ai-bridge/v1",
        "file:///api/ai-bridge/v1",
    ],
)
def test_address_is_refused(keys: None, url: str | None) -> None:
    with pytest.raises(ValidationAdapterError):
        create_adapter({"mode": "live", "bridge_url": url})


@pytest.mark.parametrize(
    "url",
    [
        "https://helpdesk.example.test/api/ai-bridge/v1",
        "https://helpdesk.example.test/support/api/http.php/ai-bridge/v1/",
        "http://127.0.0.1:18185/api/ai-bridge/v1",
        "http://[::1]:18185/api/ai-bridge/v1",
        "http://localhost:18185/api/ai-bridge/v1",
    ],
)
def test_address_is_accepted(keys: None, url: str) -> None:
    assert str(live(url).bridge.reading._http.base_url).rstrip("/") == url.rstrip("/")


def test_certificate_check_can_only_be_off_on_this_computer(keys: None) -> None:
    live("https://127.0.0.1/api/ai-bridge/v1", verify_tls=False)
    with pytest.raises(ValidationAdapterError):
        live("https://helpdesk.example.test/api/ai-bridge/v1", verify_tls=False)


@pytest.mark.parametrize("reading", ["", "short", f"{R[:-1]}ü", "r" * 129, f"{R}\n"])
def test_wrong_reading_key_is_refused_at_the_start(
    monkeypatch: pytest.MonkeyPatch, reading: str
) -> None:
    monkeypatch.setenv("OSTICKET_READING_KEY", reading)
    with pytest.raises(AuthError) as caught:
        live(LOCAL)
    assert R not in str(caught.value) and "short" not in str(caught.value)


@pytest.mark.parametrize("action", ["short", R, f"{A[:-1]}ü", "a" * 129, f"{A}\n"])
def test_wrong_action_key_is_refused_before_a_request(
    keys: None, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    monkeypatch.setenv("OSTICKET_ACTION_KEY", action)
    adapter = live(LOCAL, apply_fields=["status"], installation_id="x")
    with pytest.raises(AuthError) as caught:
        asyncio.run(adapter.bridge.action())
    assert not any(key in str(caught.value) for key in (R, A[:-1], "short"))


APPROVED: list[dict[str, Any]] = [{"customer_replies": {}}, {"apply_fields": ["status"]}]


def test_action_key_is_not_read_unless_something_can_use_it(
    keys: None, monkeypatch: pytest.MonkeyPatch, liar: str
) -> None:
    read = _watch_keys(monkeypatch)
    adapter = live(liar)
    asyncio.run(adapter.get_capabilities())
    with pytest.raises(AuthError, match="no key"):
        asyncio.run(adapter.bridge.action())
    assert read == ["OSTICKET_READING_KEY"]


@pytest.mark.parametrize("approved", APPROVED)
def test_action_key_is_read_at_its_first_use(
    keys: None, monkeypatch: pytest.MonkeyPatch, liar: str, approved: dict[str, Any]
) -> None:
    number = asyncio.run(live(liar).bridge.health()).installation_id
    read = _watch_keys(monkeypatch)

    async def go() -> None:
        adapter = live(liar, installation_id=number, **approved)
        await adapter.get_capabilities()
        assert read == ["OSTICKET_READING_KEY"]
        await adapter.bridge.action()
        await adapter.bridge.action()
        assert read == ["OSTICKET_READING_KEY", "OSTICKET_ACTION_KEY"]

    asyncio.run(go())


def _watch_keys(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    read: list[str] = []
    original = config._key

    def watched(name: str) -> str:
        read.append(name)
        return original(name)

    monkeypatch.setattr(config, "_key", watched)
    return read


@pytest.mark.parametrize("approved", APPROVED)
def test_approved_actions_need_the_id_of_the_helpdesk(keys: None, approved: dict[str, Any]) -> None:
    with pytest.raises(ValidationAdapterError, match="installation_id"):
        live(LOCAL, **approved)
    live(LOCAL, installation_id="x", **approved)


def test_a_value_in_the_wrong_place_is_not_repeated() -> None:
    with pytest.raises(ValidationAdapterError) as caught:
        create_adapter({"reading_key": "synthetic-private-value"})
    assert "synthetic-private-value" not in str(caught.value)


@pytest.mark.parametrize("value", [float("inf"), float("nan"), ".inf", 0])
def test_a_time_limit_without_end_is_refused(value: Any) -> None:
    with pytest.raises(ValidationAdapterError, match="timeout_sec"):
        create_adapter({"timeout_sec": value})


def test_exchanged_keys_are_noticed(monkeypatch: pytest.MonkeyPatch, liar: str) -> None:
    monkeypatch.setenv("OSTICKET_READING_KEY", A)
    monkeypatch.delenv("OSTICKET_ACTION_KEY", raising=False)
    adapter = create_adapter({"mode": "live", "bridge_url": liar})
    with pytest.raises(AuthError, match="another kind of key"):
        asyncio.run(adapter.get_capabilities())


def test_another_helpdesk_at_the_same_address_is_noticed(keys: None, liar: str) -> None:
    adapter = create_adapter({"mode": "live", "bridge_url": liar, "installation_id": "other"})
    with pytest.raises(AuthError, match="another osTicket installation"):
        asyncio.run(adapter.get_capabilities())


Call = Callable[[OsTicketAdapter], Coroutine[Any, Any, Any]]


async def _all_bytes(adapter: OsTicketAdapter) -> bytes:
    return b"".join([part async for part in adapter.bridge.reading.download("/attachments/1")])


USES: list[Call] = [
    lambda a: a.pull_changes(None),
    lambda a: a.get_ticket_bundle("1"),
    lambda a: a.add_internal_note("1", "Text", "saf-test-0001"),
    lambda a: a.plan_metadata_change("1", MetadataPatch(status_ref="2")),
    _all_bytes,
]


def _pinned(monkeypatch: pytest.MonkeyPatch, number: str | None) -> tuple[Wired, OsTicketAdapter]:
    """A live connector; the emulator plays its helpdesk. ``number``: "" for the right one."""
    w = wire()
    own = asyncio.run(w.adapter.bridge.health()).installation_id
    monkeypatch.setattr("saf_adapter_osticket.adapter.live_http", lambda *_: w.emulator.http())
    adapter = live(LOCAL, installation_id=own if number == "" else number)
    w.emulator.requests.clear()
    return w, adapter


def _paths(w: Wired) -> list[str]:
    return [path.rsplit("/v1", 1)[-1] for _, path, _ in w.emulator.requests]


@pytest.mark.parametrize("use", USES)
def test_another_helpdesk_gets_no_request_but_health(
    keys: None, monkeypatch: pytest.MonkeyPatch, use: Call
) -> None:
    """Without asking for the capabilities first."""
    w, adapter = _pinned(monkeypatch, "other")
    for _ in range(2):  # a refusal is not remembered as a check
        with pytest.raises(AuthError, match="another osTicket installation"):
            asyncio.run(use(adapter))
    assert _paths(w) == ["/health", "/health"]
    assert w.emulator.notes_stored == {}


def test_the_right_helpdesk_is_checked_once(keys: None, monkeypatch: pytest.MonkeyPatch) -> None:
    w, adapter = _pinned(monkeypatch, "")

    async def go() -> None:
        await asyncio.gather(*(adapter.get_ticket_version("1") for _ in range(3)))
        await adapter.add_internal_note("1", "Text", "saf-test-0001")
        await adapter.get_capabilities()

    asyncio.run(go())
    paths = _paths(w)
    assert paths[0] == "/health" and paths.count("/health") == 1


class _Silent:
    """A helpdesk that takes a moment and then does not answer."""

    asked = 0

    async def get(self, path: str, model: type[Any]) -> Any:
        self.asked += 1
        await asyncio.sleep(0.01)
        raise TransientNetworkError(f"no answer {self.asked}")


def test_who_waited_for_a_failed_check_gets_the_same_failure() -> None:
    """Otherwise five callers of a silent helpdesk wait for five checks, one after the other."""
    client = _Silent()
    bridge = Bridge(cast(BridgeClient, client), lambda: None)

    async def go() -> None:
        together = await asyncio.gather(
            *(bridge.health() for _ in range(5)), return_exceptions=True
        )
        assert [str(e) for e in together] == ["no answer 1"] * 5
        with pytest.raises(TransientNetworkError, match="no answer 2"):
            await bridge.health()  # a later call asks again

    asyncio.run(go())


def test_without_a_configured_id_nothing_more_is_asked(
    keys: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, adapter = _pinned(monkeypatch, None)
    asyncio.run(adapter.get_ticket_version("1"))
    assert _paths(w) == ["/tickets/1/version"]


def test_the_variable_of_the_action_key_is_named(keys: None) -> None:
    """The core asks for it, so that its MCP server refuses to start with the key (core #112)."""
    assert create_adapter({}).sending_key_variables() == ("OSTICKET_ACTION_KEY",)
    renamed = live(LOCAL, action_key_env="MY_ACTION_KEY")
    assert renamed.sending_key_variables() == ("MY_ACTION_KEY", "OSTICKET_ACTION_KEY")
    settings = {"action_key_env": "MY_ACTION_KEY", "reading_key_env": "OSTICKET_ACTION_KEY"}
    assert create_adapter(settings).sending_key_variables() == ("MY_ACTION_KEY",)
