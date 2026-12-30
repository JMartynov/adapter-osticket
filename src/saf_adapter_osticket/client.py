"""HTTP client of the bridge (contract, sections 2 and 4; ADR-005).

* Requests that change nothing are repeated after 429, 502, 503, 504 and connection errors, but
  not a text search that took too long.
* A write is sent exactly once. Whatever is not certainly "nothing stored" is
  ``WriteTimeoutUnknownOutcome``: the caller looks it up and never repeats it blindly.
* A whole request has a time limit; a request that reaches it counts as one without an answer.
* Logs carry method, path without ids, status, time and request id; never keys or texts.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
import uuid
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from enum import Enum
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, TypeVar

import httpx
from pydantic import ValidationError
from saf_adapter_sdk import (
    AdapterError,
    AuthError,
    ConnectionFacts,
    RateLimitError,
    RateLimitProfile,
    TransientNetworkError,
    ValidationAdapterError,
    WriteNotSentError,
    WriteTimeoutUnknownOutcome,
)

from .connection import connection_of
from .errors import DEFAULT_RETRY_SEC, SEARCH_TIMEOUT, Refusal, read_error, write_error
from .wire import Answer

log = logging.getLogger("saf_adapter_osticket.http")
A = TypeVar("A", bound=Answer)
Sleep = Callable[[float], Awaitable[None]]
Params = Mapping[str, str | int]
#: Raises if the request must not be sent.
Check = Callable[[], Awaitable[object]]
HEALTH = "/health"
CHUNK_BYTES = 64 * 1024
#: The bridge keeps its answers at about 1 MB (contract, "Limits").
MAX_ANSWER_BYTES = 4 * 1024 * 1024
#: The limit of ``httpx`` counts for each read: a dripping server could hold a request for ever.
#: The whole request gets this in addition [proposed]: the longest answer at 105 KB a second.
TRANSFER_SEC = 40.0
#: osTicket's own answer for an address that no plugin serves: certainly nothing was stored.
_NO_BRIDGE = b"URL not supported"
#: Compressed answers are neither asked for nor read: unpacking could need any amount of memory.
_PLAIN = {"Accept-Encoding": "identity"}
RETRY_STATUS = frozenset({429, 502, 503, 504})
#: Certainly before the request left: nothing can be stored.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)
_ID = re.compile(r"/(?!v1/)[^/]*\d[^/]*(?=/|$)")


@contextmanager
def before_the_write() -> Iterator[None]:
    """For the reads and checks before a write: if one gets no answer, the write was not sent."""
    try:
        yield
    except TransientNetworkError as exc:
        raise WriteNotSentError("no answer before the write, nothing was sent") from exc


class _Failure(Enum):
    NOT_SENT = "not sent"
    #: Sent or not, answered or not: nobody knows.
    LOST = "lost"


NO_LIMIT = RateLimitProfile(requests_per_window=10_000, window_sec=1, max_concurrent_requests=5)


def silence_http_library() -> None:
    """``httpx`` logs full addresses and ``httpcore`` headers; this client writes its own line."""
    for name in ("httpx", "httpcore"):
        logger = logging.getLogger(name)
        logger.setLevel(max(logger.level, logging.WARNING))


def no_cookies() -> CookieJar:
    """osTicket sets a session cookie on every answer; it is neither kept nor returned."""
    return CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))


def retry_after(response: httpx.Response) -> float:
    try:
        seconds = float(response.headers.get("Retry-After", ""))
    except ValueError:
        return DEFAULT_RETRY_SEC
    return seconds if 0 < seconds < 86_400 else DEFAULT_RETRY_SEC


class Limiter:
    """The connector limits itself: the bridge has no request counter (contract, "Limits")."""

    def __init__(self, profile: RateLimitProfile, sleep: Sleep = asyncio.sleep) -> None:
        self._profile = profile
        self._sleep = sleep
        self._slots = asyncio.Semaphore(profile.max_concurrent_requests)
        self._sent: deque[float] = deque()

    @asynccontextmanager
    async def turn(self) -> AsyncGenerator[None, None]:
        async with self._slots:
            while (wait := self._wait(time.monotonic())) > 0:
                await self._sleep(wait)
            yield

    def _wait(self, now: float) -> float:
        """0 books the request."""
        window = self._profile.window_sec
        while self._sent and now - self._sent[0] >= window:
            self._sent.popleft()
        if len(self._sent) < self._profile.requests_per_window:
            self._sent.append(now)
            return 0.0
        return max(self._sent[0] + window - now, 0.001)


@dataclass(frozen=True)
class Retries:
    """For requests that change nothing."""

    max_attempts: int = 3
    max_wait_sec: float = 10.0


@dataclass(frozen=True)
class _Request:
    method: str
    path: str
    params: Params | None = None
    json: Mapping[str, Any] | None = None
    before: Callable[[], None] | None = None

    @property
    def template(self) -> str:
        """The path without ids, for logs and errors."""
        return _ID.sub("/{id}", self.path)

    @property
    def correlation_id(self) -> str:
        return str((self.json or {}).get("correlation_id") or "-")

    @property
    def expected_version(self) -> str:
        return str((self.json or {}).get("expected_version") or "")


class BridgeClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        limiter: Limiter | None = None,
        retries: Retries | None = None,
        sleep: Sleep = asyncio.sleep,
        total_sec: float = 20.0 + TRANSFER_SEC,
    ) -> None:
        silence_http_library()
        self._http = http
        self._limiter = limiter or Limiter(NO_LIMIT, sleep)
        self._retries = retries or Retries()
        self._sleep = sleep
        self._total_sec = total_sec
        #: Asked before every request except ``/health``, which it needs itself.
        self.before_use: Check | None = None
        #: Asked before each write and delete.
        self.before_write: Check | None = None

    @property
    def connection(self) -> ConnectionFacts:
        return connection_of(self._http)

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ requests
    async def get(self, path: str, model: type[A], params: Params | None = None) -> A:
        return await self._repeatable(_Request("GET", path, params=params), model)

    async def ask(self, path: str, model: type[A], json: Mapping[str, Any]) -> A:
        """A ``POST`` that changes nothing, such as a dry run."""
        return await self._repeatable(_Request("POST", path, json=json), model)

    async def write(
        self,
        path: str,
        model: type[A],
        json: Mapping[str, Any],
        *,
        before: Callable[[], None] | None = None,
    ) -> A:
        """Sent once, never repeated. ``json`` names the correlation id and expected version.
        ``before`` runs after the wait for the limiter; if it raises, nothing is sent."""
        return await self._once(_Request("POST", path, json=json or None, before=before), model)

    async def delete(self, path: str, model: type[A]) -> A:
        """Sent once, never repeated."""
        return await self._once(_Request("DELETE", path), model)

    async def _check_use(self, path: str) -> None:
        if self.before_use is not None and path != HEALTH:
            await self.before_use()

    async def _once(self, request: _Request, model: type[A]) -> A:
        with before_the_write():
            await self._check_use(request.path)
            if self.before_write is not None:
                await self.before_write()
        response = await self._try(request)
        if response is _Failure.NOT_SENT:
            raise WriteNotSentError("no connection, nothing was sent")
        if isinstance(response, _Failure):
            raise WriteTimeoutUnknownOutcome(request.correlation_id)
        return _written(response, request, model)

    async def _try(self, request: _Request) -> httpx.Response | _Failure:
        """Errors of ``httpx`` hold the request with the key. They end here, so that they are not
        even the context of the error that the caller gets."""
        try:
            return await self._send(request)
        except _NOT_SENT:
            return _Failure.NOT_SENT
        except httpx.HTTPError:
            return _Failure.LOST

    async def _repeatable(self, request: _Request, model: type[A]) -> A:
        await self._check_use(request.path)
        for attempt in range(1, self._retries.max_attempts):
            response = await self._try(request)
            if isinstance(response, _Failure):
                await self._sleep(self._backoff(attempt))
                continue
            if response.status_code not in RETRY_STATUS or _is_search_timeout(response):
                return _read(response, model)
            await self._sleep(self._backoff(attempt, response))
        response = await self._try(request)
        if isinstance(response, _Failure):
            raise TransientNetworkError(f"{request.method} {request.template} failed")
        return _read(response, model)

    async def download(self, path: str) -> AsyncGenerator[bytes, None]:
        """The bytes as they arrive, asked for once. The caller limits size and time: a healthy
        large file can take longer than any other answer."""
        await self._check_use(path)
        received, expected = 0, -1
        try:
            async with (
                self._limiter.turn(),
                self._http.stream("GET", path, headers=_PLAIN | _request_id()) as response,
            ):
                log.info(
                    "osticket GET %s status=%s",
                    _Request("GET", path).template,
                    response.status_code,
                )
                expected = await _check_download(response)
                async for chunk in response.aiter_bytes(CHUNK_BYTES):
                    received += len(chunk)
                    if received > expected:
                        break
                    yield chunk
        except httpx.HTTPError:
            received = -2  # the error itself holds the request with the key
        if received != expected:
            raise TransientNetworkError("the file did not arrive completely")

    # ------------------------------------------------------------------ helpers
    async def _send(self, request: _Request) -> httpx.Response:
        request_id = _request_id()
        started = time.perf_counter()
        status = "error"
        try:
            async with self._limiter.turn():
                if request.before is not None:
                    request.before()
                async with (
                    self._whole_request(),
                    self._http.stream(
                        request.method,
                        request.path,
                        params=request.params,
                        json=request.json,
                        headers=_PLAIN | request_id,
                    ) as response,
                ):
                    status = str(response.status_code)
                    return await _complete(response)
        finally:
            log.info(
                "osticket %s %s status=%s latency_ms=%d request=%s",
                request.method,
                request.template,
                status,
                (time.perf_counter() - started) * 1000,
                request_id["X-Request-Id"],
            )

    @asynccontextmanager
    async def _whole_request(self) -> AsyncGenerator[None, None]:
        """Too long is the same as a lost answer. Cancelling from outside stays what it is."""
        try:
            async with asyncio.timeout(self._total_sec):
                yield
        except TimeoutError:
            raise httpx.ReadTimeout("the whole answer took too long") from None

    def _backoff(self, attempt: int, response: httpx.Response | None = None) -> float:
        base = 0.25 * 2 ** (attempt - 1)
        if response is not None and "Retry-After" in response.headers:
            base = retry_after(response)
        jitter = random.uniform(0, min(0.25, base / 4))  # noqa: S311 - not crypto
        return float(min(base + jitter, self._retries.max_wait_sec))


def _request_id() -> dict[str, str]:
    return {"X-Request-Id": uuid.uuid4().hex}


async def _complete(response: httpx.Response) -> httpx.Response:
    """The answer with its text. One that is compressed or longer than any answer of the bridge
    comes back empty: then it counts as something else than the bridge."""
    kept = {k: v for k, v in response.headers.items() if k.lower() == "retry-after"}
    empty = httpx.Response(response.status_code, headers=kept)
    if not _is_plain(response):
        return empty
    parts, size = [], 0
    async for chunk in response.aiter_bytes(CHUNK_BYTES):
        size += len(chunk)
        if size > MAX_ANSWER_BYTES:
            return empty
        parts.append(chunk)
    return httpx.Response(response.status_code, headers=kept, content=b"".join(parts))


def _is_plain(response: httpx.Response) -> bool:
    return str(response.headers.get("Content-Encoding", "identity")).lower() == "identity"


def _json(response: httpx.Response) -> dict[str, Any] | None:
    """The bridge's answer, or ``None`` if something else answered (contract, section 2)."""
    try:
        body = response.json()
    except (ValueError, RecursionError):
        return None
    if not isinstance(body, dict) or not isinstance(body.get("ok"), bool):
        return None
    return body if body["ok"] is (200 <= response.status_code < 300) else None


def _is_search_timeout(response: httpx.Response) -> bool:
    return (_json(response) or {}).get("error_code") == SEARCH_TIMEOUT


def _not_the_bridge(response: httpx.Response) -> AuthError | ValidationAdapterError | None:
    """A read got a 4xx that is not the bridge's: osTicket without the plugin, or a proxy."""
    code = response.status_code
    if code in (401, 403):
        return AuthError(f"the web server refused the request ({code})")
    if 400 <= code < 500:
        return ValidationAdapterError(f"bridge not available ({code}, not an answer of the bridge)")
    return None


def _body(response: httpx.Response) -> dict[str, Any] | None:
    if response.status_code == 429:
        raise RateLimitError(retry_after(response))
    return _json(response)


def _unknown_unless_no_bridge(response: httpx.Response, cid: str) -> AdapterError:
    """Any other answer can come from a proxy or from PHP after the bridge had stored or sent."""
    if response.status_code == 400 and response.content.strip() == _NO_BRIDGE:
        return ValidationAdapterError("bridge not available, nothing stored")
    return WriteTimeoutUnknownOutcome(cid)


def _written(response: httpx.Response, request: _Request, model: type[A]) -> A:
    cid = request.correlation_id
    body = _body(response)
    if body is None:
        raise _unknown_unless_no_bridge(response, cid)
    if body["ok"] is False:
        refusal = Refusal.of(response.status_code, body, retry_after(response))
        raise write_error(refusal, cid, request.expected_version)
    try:
        return model.model_validate(body)
    except ValidationError:
        raise WriteTimeoutUnknownOutcome(cid, "the answer to a write is unusable") from None


def _read(response: httpx.Response, model: type[A]) -> A:
    body = _body(response)
    if body is None:
        raise _unreadable(response)
    if body["ok"] is False:
        raise read_error(Refusal.of(response.status_code, body, retry_after(response)))
    try:
        return model.model_validate(body)
    except ValidationError as exc:
        raise ValidationAdapterError(f"unusable {model.__name__}: {_places(exc)}") from None


def _unreadable(response: httpx.Response) -> AdapterError:
    if response.status_code >= 500:
        return TransientNetworkError(f"server error {response.status_code}")
    return _not_the_bridge(response) or ValidationAdapterError(
        f"bridge not available ({response.status_code}, not an answer of the bridge)"
    )


def _places(exc: ValidationError) -> str:
    """Names only: a value could be text of a ticket."""
    return ", ".join(sorted({".".join(map(str, e["loc"])) for e in exc.errors()})[:5])


async def _check_download(response: httpx.Response) -> int:
    """The announced length. A compressed answer is refused: unpacking it could need any amount
    of memory before the caller's limit is asked."""
    if response.status_code != 200:
        _read(await _complete(response), Answer)  # raises
        raise ValidationAdapterError("no file in the answer")
    kind = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if kind != "application/octet-stream":
        raise ValidationAdapterError("bridge not available (the answer is no file)")
    if not _is_plain(response):
        raise ValidationAdapterError("the file arrived in a compressed answer")
    return _announced_length(response)


def _announced_length(response: httpx.Response) -> int:
    length = response.headers.get("Content-Length", "")
    if not (length.isascii() and length.isdigit()):
        raise ValidationAdapterError("the file arrived without its length")
    return int(length)
