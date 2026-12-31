"""The HTTP client. What is repeated, what is never repeated, and what an answer means."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import ssl
import threading
import tracemalloc
from collections.abc import Awaitable, Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import httpx
import pytest
from emulated import wire
from saf_adapter_sdk import (
    AdapterError,
    AuthError,
    CapabilityNotSupportedError,
    NotFoundError,
    RateLimitError,
    RateLimitProfile,
    ReplyNotPossibleError,
    StaleContextError,
    TransientNetworkError,
    ValidationAdapterError,
    WriteNotSentError,
    WriteTimeoutUnknownOutcome,
)

from saf_adapter_osticket.adapter import build_bridge, live_http
from saf_adapter_osticket.client import MAX_ANSWER_BYTES, BridgeClient, Limiter
from saf_adapter_osticket.config import OsTicketSettings
from saf_adapter_osticket.wire import NoteResult, TicketVersion

BASE = "https://helpdesk.example.test/api/ai-bridge/v1"
NOTE = {"body": "x", "correlation_id": "saf-test-0001", "expected_version": "v1-" + "0" * 32}
Handler = Callable[[httpx.Request], httpx.Response]


def client(handler: Handler, waits: list[float] | None = None) -> BridgeClient:
    async def sleep(seconds: float) -> None:
        if waits is not None:
            waits.append(seconds)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=BASE)
    return BridgeClient(http, sleep=sleep)


def refusal(status: int, code: str, **more: Any) -> httpx.Response:
    body = {"ok": False, "error_code": code, "message": "m", "reasons": [], "request_id": "r"}
    return httpx.Response(status, json=body | more)


def outcome(answer: httpx.Response | Exception, *, write: bool) -> tuple[type[Exception], int]:
    """The error and how often the request was sent."""
    sent = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        if isinstance(answer, Exception):
            raise answer
        return answer

    bridge = client(handle)

    async def go() -> None:
        if write:
            await bridge.write("/tickets/1/notes", NoteResult, NOTE)
        else:
            await bridge.get("/tickets/1/version", TicketVersion)

    with pytest.raises(AdapterError) as caught:
        asyncio.run(go())
    return type(caught.value), sent


HTML = "<html>private detail</html>"
#: What a proxy or web server can answer although the bridge did its work.
PROXY = (400, 401, 403, 404, 405, 408, 409, 410, 413, 422, 499)


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(200, html=HTML), WriteTimeoutUnknownOutcome),
        (httpx.Response(302, headers={"Location": "/login"}), WriteTimeoutUnknownOutcome),
        (httpx.Response(500, html=HTML), WriteTimeoutUnknownOutcome),
        (httpx.Response(504, html=HTML), WriteTimeoutUnknownOutcome),
        (httpx.Response(200, json={"ok": True}), WriteTimeoutUnknownOutcome),
        (httpx.Response(200, json=["ok"]), WriteTimeoutUnknownOutcome),
        (httpx.Response(500, json={"ok": True}), WriteTimeoutUnknownOutcome),
        (httpx.Response(429, html=HTML), RateLimitError),
        (httpx.Response(400, text="URL not supported"), ValidationAdapterError),
        (httpx.Response(400, text="URL not supported\n"), ValidationAdapterError),
        (httpx.Response(400, html="<p>URL not supported</p>"), WriteTimeoutUnknownOutcome),
        (httpx.Response(404, text="URL not supported"), WriteTimeoutUnknownOutcome),
        *((httpx.Response(status, html=HTML), WriteTimeoutUnknownOutcome) for status in PROXY),
        *((httpx.Response(status), WriteTimeoutUnknownOutcome) for status in PROXY),
        (httpx.Response(404, json={"ok": True}), WriteTimeoutUnknownOutcome),
        (refusal(404, "NOT_FOUND"), WriteTimeoutUnknownOutcome),
        (refusal(404, "NOT_FOUND", stored="unknown"), WriteTimeoutUnknownOutcome),
        (refusal(404, "NOT_FOUND", stored="no"), NotFoundError),
        (refusal(401, "UNAUTHORIZED", stored="no"), AuthError),
        (refusal(503, "BUSY"), WriteTimeoutUnknownOutcome),
        (refusal(500, "INTERNAL_ERROR"), WriteTimeoutUnknownOutcome),
        (refusal(500, "INTERNAL_ERROR", stored="unknown"), WriteTimeoutUnknownOutcome),
        (refusal(500, "INTERNAL_ERROR", stored="no"), TransientNetworkError),
        (refusal(503, "BUSY", stored="no"), RateLimitError),
        (refusal(409, "STALE_CONTEXT", stored="no"), StaleContextError),
        (httpx.ReadTimeout("x"), WriteTimeoutUnknownOutcome),
        (httpx.RemoteProtocolError("x"), WriteTimeoutUnknownOutcome),
        (httpx.WriteError("x"), WriteTimeoutUnknownOutcome),
        (httpx.ConnectError("x"), WriteNotSentError),
        (httpx.ConnectTimeout("x"), WriteNotSentError),
    ],
)
def test_a_write_is_sent_once(answer: httpx.Response | Exception, error: type[Exception]) -> None:
    assert outcome(answer, write=True) == (error, 1)


@pytest.mark.parametrize(
    ("answer", "error", "sent"),
    [
        (httpx.Response(200, html=HTML), ValidationAdapterError, 1),
        (httpx.Response(302), ValidationAdapterError, 1),
        (httpx.Response(200, json={"ok": True}), ValidationAdapterError, 1),
        (httpx.Response(400, text="URL not supported"), ValidationAdapterError, 1),
        (httpx.Response(401, html=HTML), AuthError, 1),
        (httpx.Response(403, html=HTML), AuthError, 1),
        (httpx.Response(404, html=HTML), ValidationAdapterError, 1),
        (httpx.Response(408, html=HTML), ValidationAdapterError, 1),
        (httpx.Response(500, html=HTML), TransientNetworkError, 1),
        (httpx.Response(429, html=HTML), RateLimitError, 3),
        (httpx.Response(502, html=HTML), TransientNetworkError, 3),
        (refusal(500, "INTERNAL_ERROR"), TransientNetworkError, 1),
        (httpx.ReadTimeout("x"), TransientNetworkError, 3),
        (refusal(401, "UNAUTHORIZED"), AuthError, 1),
        (refusal(403, "FORBIDDEN_IP"), AuthError, 1),
        (refusal(403, "HTTPS_REQUIRED"), AuthError, 1),
        (refusal(403, "KEY_NOT_ALLOWED"), AuthError, 1),
        (refusal(403, "FEATURE_DISABLED"), CapabilityNotSupportedError, 1),
        (refusal(404, "NOT_FOUND"), NotFoundError, 1),
        (refusal(405, "METHOD_NOT_ALLOWED"), ValidationAdapterError, 1),
        (refusal(413, "PAYLOAD_TOO_LARGE"), ValidationAdapterError, 1),
        (refusal(422, "VALIDATION_ERROR"), ValidationAdapterError, 1),
        (refusal(422, "TEXT_NOT_STORABLE"), ReplyNotPossibleError, 1),
        (refusal(409, "REPLY_NOT_POSSIBLE", reasons=["locked"]), ReplyNotPossibleError, 1),
        (refusal(418, "SOMETHING_NEW"), ValidationAdapterError, 1),
    ],
)
def test_a_read_is_repeated_a_few_times(
    answer: httpx.Response | Exception, error: type[Exception], sent: int
) -> None:
    assert outcome(answer, write=False) == (error, sent)


async def _write(bridge: BridgeClient) -> object:
    return await bridge.write("/tickets/1/notes", NoteResult, NOTE)


async def _read(bridge: BridgeClient) -> object:
    return await bridge.get("/tickets/1/version", TicketVersion)


async def _download(bridge: BridgeClient) -> object:
    return [part async for part in bridge.download("/attachments/1")]


CALLS = (_write, _read, _download)


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("kind", [httpx.ConnectError, httpx.ReadTimeout, httpx.ReadError])
def test_errors_do_not_lead_to_the_request_with_the_key(
    call: Callable[[BridgeClient], Any], kind: type[httpx.RequestError]
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise kind("x", request=request)

    with pytest.raises(AdapterError) as caught:
        asyncio.run(call(client(handle)))
    error: BaseException | None = caught.value
    while error is not None:
        assert not isinstance(error, httpx.HTTPError)
        error = error.__cause__ or error.__context__


# ------------------------------------------------------------------ size of an answer


@pytest.fixture
def serve() -> Iterator[Callable[[bytes, str], str]]:
    """A real server: only there does ``httpx`` unpack an answer while it arrives."""
    servers: list[HTTPServer] = []

    def start(body: bytes, encoding: str) -> str:
        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Encoding", encoding)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                with contextlib.suppress(OSError):  # the client stops reading
                    self.wfile.write(body)

            do_GET = do_POST = _answer  # noqa: N815 - names fixed by http.server

            def log_message(self, format: str, *args: Any) -> None:
                pass

        servers.append(HTTPServer(("127.0.0.1", 0), Handler))
        threading.Thread(target=servers[-1].serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{servers[-1].server_port}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("encoding", ["gzip", "identity"])
@pytest.mark.parametrize(
    ("call", "error"), [(_write, WriteTimeoutUnknownOutcome), (_read, ValidationAdapterError)]
)
def test_a_huge_answer_is_not_loaded(
    serve: Callable[[bytes, str], str],
    encoding: str,
    call: Callable[[BridgeClient], Any],
    error: type[Exception],
) -> None:
    body = b" " * (60 * 1024 * 1024)
    if encoding == "gzip":
        body = gzip.compress(body)

    async def go() -> None:
        async with httpx.AsyncClient(base_url=serve(body, encoding), trust_env=False) as http:
            await call(BridgeClient(http))

    tracemalloc.start()
    try:
        with pytest.raises(error):
            asyncio.run(go())
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 3 * MAX_ANSWER_BYTES


def test_an_answer_of_the_allowed_size_is_read(serve: Callable[[bytes, str], str]) -> None:
    body = b'{"ok": true, "version_token": "v"}'.ljust(MAX_ANSWER_BYTES)

    async def go() -> TicketVersion:
        async with httpx.AsyncClient(base_url=serve(body, "identity"), trust_env=False) as http:
            return await BridgeClient(http).get("/tickets/1/version", TicketVersion)

    assert asyncio.run(go()).ok


# ------------------------------------------------------------------ time of an answer

DRIP = 0.05
HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: 8\r\n\r\n"


async def _dripping(
    body: bytes, use: Callable[[httpx.AsyncClient], Awaitable[None]], head: bytes = HEAD
) -> int:
    """``use`` gets a client of a server that sends ``body`` byte by byte, so no single read takes
    long. Returns the number of requests."""
    asked = 0

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal asked
        await reader.readuntil(b"\r\n\r\n")
        asked += 1
        writer.write(head)
        with contextlib.suppress(OSError):
            for byte in body:
                writer.write(bytes([byte]))
                await writer.drain()
                await asyncio.sleep(DRIP)
            writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    address = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    try:
        async with httpx.AsyncClient(base_url=address, timeout=5, trust_env=False) as http:
            await use(http)
    finally:
        server.close()
    return asked


async def _no_sleep(_: float) -> None:
    pass


ONE_SLOT = RateLimitProfile(requests_per_window=100, window_sec=1, max_concurrent_requests=1)


@pytest.mark.parametrize("head", [HEAD.replace(b"8", b"9000"), b""], ids=["body", "headers"])
@pytest.mark.parametrize(
    ("call", "error", "sent"),
    [(_write, WriteTimeoutUnknownOutcome, 1), (_read, TransientNetworkError, 3)],
)
def test_a_dripping_answer_is_a_lost_one(
    head: bytes, call: Callable[[BridgeClient], Any], error: type[Exception], sent: int
) -> None:
    async def use(http: httpx.AsyncClient) -> None:
        limiter = Limiter(ONE_SLOT)
        bridge = BridgeClient(http, limiter=limiter, sleep=_no_sleep, total_sec=4 * DRIP)
        with pytest.raises(error) as caught:
            await call(bridge)
        assert caught.value.__context__ is None
        async with asyncio.timeout(1), limiter.turn():  # the slot is free again
            pass

    assert asyncio.run(asyncio.wait_for(_dripping(b"HTTP/1.1 " * 100, use, head), 10)) == sent


def test_cancelling_from_outside_is_no_lost_answer() -> None:
    async def use(http: httpx.AsyncClient) -> None:
        bridge = BridgeClient(http, total_sec=60)
        with pytest.raises(TimeoutError):  # of the caller, not an error of the connector
            async with asyncio.timeout(3 * DRIP):
                await _write(bridge)

    assert asyncio.run(_dripping(b" " * 200, use, HEAD.replace(b"8", b"9000"))) == 1


def test_waiting_for_the_limiter_does_not_count() -> None:
    """The second request waits for a second."""
    profile = RateLimitProfile(requests_per_window=1, window_sec=1, max_concurrent_requests=1)
    answer = httpx.Response(200, json={"ok": True, "version_token": "v"})

    async def go() -> None:
        transport = httpx.MockTransport(lambda _: answer)
        http = httpx.AsyncClient(transport=transport, base_url=BASE)
        bridge = BridgeClient(http, limiter=Limiter(profile), total_sec=0.5)
        await _read(bridge)
        await _read(bridge)

    asyncio.run(go())


def test_a_download_has_only_the_limit_of_the_caller() -> None:
    async def use(http: httpx.AsyncClient) -> None:
        bridge = BridgeClient(http, total_sec=2 * DRIP)
        assert b"".join([part async for part in bridge.download("/attachments/1")]) == b"12345678"

    asyncio.run(_dripping(b"12345678", use))


def test_the_limit_grows_with_the_setting() -> None:
    """Time until the first byte, and then enough for the longest answer at 100 KB a second."""
    settings = OsTicketSettings(mode="live", bridge_url=BASE, timeout_sec=30)
    bridge = build_bridge(settings, live_http(settings, "k" * 43), lambda: None)
    assert bridge.reading._total_sec == 70 and BridgeClient(httpx.AsyncClient())._total_sec == 60
    assert MAX_ANSWER_BYTES / 40 < 110_000


def test_answer_text_is_in_no_error() -> None:
    bridge = client(lambda _: httpx.Response(200, json={"ok": True, "version_token": 5, "x": HTML}))
    with pytest.raises(ValidationAdapterError) as caught:
        asyncio.run(bridge.get("/tickets/1/version", TicketVersion))
    assert "private" not in str(caught.value) and caught.value.__cause__ is None


def test_wait_time_of_the_server_is_used_and_bounded() -> None:
    waits: list[float] = []
    long = httpx.Response(429, headers={"Retry-After": "600"})
    with pytest.raises(RateLimitError) as caught:
        asyncio.run(client(lambda _: long, waits).get("/tickets/1/version", TicketVersion))
    assert waits == [10.0, 10.0] and caught.value.retry_after_sec == 600


def test_session_cookie_is_neither_kept_nor_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Cookie"))
        body = {"ok": True, "version_token": "v"}
        return httpx.Response(200, json=body, headers={"Set-Cookie": "OSTSESSID=1; path=/"})

    settings = OsTicketSettings(mode="live", bridge_url=BASE)
    http = live_http(settings, "k" * 43)
    monkeypatch.setattr(http, "_transport", httpx.MockTransport(handle))
    bridge = BridgeClient(http)

    async def twice() -> None:
        await bridge.get("/tickets/1/version", TicketVersion)
        await bridge.get("/tickets/1/version", TicketVersion)

    asyncio.run(twice())
    assert seen == [None, None]


def test_live_client_checks_the_certificate_and_follows_nothing() -> None:
    http = live_http(OsTicketSettings(mode="live", bridge_url=BASE), "k" * 43)
    context = http._transport._pool._ssl_context  # type: ignore[attr-defined]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert not http.follow_redirects and not http.trust_env


def test_connector_limits_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    monkeypatch.setattr("saf_adapter_osticket.client.time.monotonic", lambda: clock[0])

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    profile = RateLimitProfile(requests_per_window=2, window_sec=10, max_concurrent_requests=1)
    limiter, starts = Limiter(profile, sleep), []

    async def go() -> None:
        for _ in range(5):
            async with limiter.turn():
                starts.append(clock[0])

    asyncio.run(go())
    assert starts == [0, 0, 10, 10, 20]


# ------------------------------------------------------------------ downloads


def download(answer: httpx.Response) -> bytes:
    async def go() -> bytes:
        return b"".join(
            [part async for part in client(lambda _: answer).download("/attachments/1")]
        )

    return asyncio.run(go())


OCTETS = {"Content-Type": "application/octet-stream"}


def octets(content: bytes = b"", **headers: str) -> httpx.Response:
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return httpx.Response(200, content=content, headers=OCTETS | named)


NO_LENGTH = httpx.Response(200, stream=httpx.ByteStream(b"abc"), headers=OCTETS)


def test_download_arrives_complete() -> None:
    assert download(httpx.Response(200, content=b"abc", headers=OCTETS)) == b"abc"


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(200, html=HTML), ValidationAdapterError),
        (httpx.Response(302, headers={"Location": "https://other.test"}), ValidationAdapterError),
        (
            octets(b"abc", Content_Length="5"),
            TransientNetworkError,
        ),
        (
            octets(b"abcdef", Content_Length="5"),
            TransientNetworkError,
        ),
        (
            octets(Content_Encoding="gzip"),
            ValidationAdapterError,
        ),
        (
            httpx.Response(200, stream=httpx.ByteStream(b"abc"), headers=OCTETS),
            ValidationAdapterError,
        ),
        (refusal(404, "NOT_FOUND"), NotFoundError),
        (refusal(413, "PAYLOAD_TOO_LARGE"), ValidationAdapterError),
        (httpx.Response(429), RateLimitError),
        (httpx.Response(502, html=HTML), TransientNetworkError),
    ],
)
def test_wrong_download_is_refused(answer: httpx.Response, error: type[Exception]) -> None:
    with pytest.raises(error):
        download(answer)


def test_permanent_limit_names_the_wait() -> None:
    w = wire(["rate_limit"])
    with pytest.raises(RateLimitError):
        asyncio.run(w.adapter.get_ticket_bundle(w.ticket))
    assert len(w.sleeps) == 2
