"""The bridge's addresses over the emulated helpdesk (contract, sections 2 to 9).

``faults`` make it fail on purpose. Used up by the first matching request:
``write_timeout_after_commit``, ``write_timeout_before_commit``, ``silent_200_no_persist``,
``html_after_commit``, ``internal_error_after_commit``, ``occ_version_bump`` (notes),
``reply_timeout_after_commit``, ``reply_crosses`` (replies),
``metadata_timeout_after_commit``, ``metadata_silent`` (field changes), ``busy``, ``server_error``.
``search_busy``, ``search_timeout`` (searches with a text).
Permanent: ``rate_limit``, ``html_answers``, ``bridge_missing``, ``many_related``,
``index_incomplete``, ``contract_1_0`` (an older plugin without the search), ``contract_1_2``
(an older plugin that does not say when the end of a text is missing).
"""

from __future__ import annotations

import re
import secrets
import uuid
from typing import Any, NamedTuple

import httpx
from pydantic import ValidationError

from ..client import no_cookies
from ..config import EmulatorSettings
from ..connection import EmulatorTransport
from .reading import Reading
from .replying import Replies
from .searching import Searching
from .state import FAULTS, Answer, Broken, Call, Handler, Refused
from .store import Locked
from .test_endpoints import TestEndpoints
from .writing import FieldChanges, Notes

ROOTS = ("/api/ai-bridge/v1", "/api/http.php/ai-bridge/v1")
BASE_URL = f"https://emulator.invalid{ROOTS[0]}"
_STATUS = {
    "INVALID_REQUEST": 400,
    "UNAUTHORIZED": 401,
    "KEY_NOT_ALLOWED": 403,
    "FEATURE_DISABLED": 403,
    "NOT_FOUND": 404,
    "METHOD_NOT_ALLOWED": 405,
    "STALE_CONTEXT": 409,
    "REPLY_NOT_POSSIBLE": 409,
    "ACTION_NOT_POSSIBLE": 409,
    "PAYLOAD_TOO_LARGE": 413,
    "VALIDATION_ERROR": 422,
    "TEXT_NOT_STORABLE": 422,
    "INTERNAL_ERROR": 500,
    "BUSY": 503,
    "SEARCH_TIMEOUT": 504,
}


#: Method → keys that may use it, and what answers.
Methods = dict[str, tuple[frozenset[str], Handler]]


class Route(NamedTuple):
    #: Below the root.
    path: str
    methods: Methods
    ids: tuple[str, ...]


def _request_id(request: httpx.Request) -> str:
    return request.headers.get("X-Request-Id") or uuid.uuid4().hex


def _error(refusal: Refused, writing: bool, request_id: str) -> Answer:
    code = refusal.code
    body = {"ok": False, "error_code": code, "message": f"Refused: {code}."}
    body |= {"reasons": list(refusal.reasons), "request_id": request_id}
    if writing:
        body["stored"] = "no"
    return _STATUS[code], body


def _response(answer: Answer, request_id: str) -> httpx.Response:
    headers = {"X-Request-Id": request_id, "Cache-Control": "no-store"}
    headers |= {"X-Content-Type-Options": "nosniff", "Set-Cookie": "OSTSESSID=emulated; path=/"}
    if isinstance(answer, httpx.Response):
        answer.headers.update(headers)
        return answer
    status, body = answer
    if status == 503:
        headers["Retry-After"] = "2"
    return httpx.Response(status, json=body, headers=headers)


def _of_method(request: httpx.Request, route: Route) -> tuple[frozenset[str], Handler]:
    testing = route.path.startswith("/__test__/")
    if not route.methods:
        raise Refused("NOT_FOUND")
    if "_method" in request.url.params and not testing:  # osTicket would follow it
        raise Refused("INVALID_REQUEST")
    if request.method not in route.methods:
        raise Refused("NOT_FOUND" if testing else "METHOD_NOT_ALLOWED")
    return route.methods[request.method]


#: The requests that change a ticket. Some that only read are a ``POST``, too.
WRITES = ("/notes", "/metadata", "/replies")


class BridgeEmulator(Reading, Searching, Notes, FieldChanges, Replies):
    def __init__(self, settings: EmulatorSettings | None = None) -> None:
        super().__init__(settings)
        #: New for every emulator and known to nobody else. A test that changes a key adds its
        #: successor as ``reading_next`` or ``action_next``; both then work, as in the bridge.
        self.keys = {kind: secrets.token_urlsafe(48) for kind in ("reading", "action", "test")}
        #: Every request as (method, path below the root, key kind), for tests.
        self.requests: list[tuple[str, str, str]] = []
        self._routes = self._product_routes() + self._test_routes()

    # ------------------------------------------------------------------ connections
    def http(self, key: str = "reading", *, owned: bool = False) -> httpx.AsyncClient:
        """A client with one of the emulator's keys. ``owned``: closing it closes the state."""
        transport = EmulatorTransport(self.handle, self.desk.store.close if owned else None)
        return httpx.AsyncClient(
            transport=transport,
            base_url=BASE_URL,
            headers={"X-API-Key": self.keys[key]},
            cookies=no_cookies(),
        )

    # ------------------------------------------------------------------ one request
    def handle(self, request: httpx.Request) -> httpx.Response:
        """One transaction, so that several processes can share a file. A lost answer
        (``TransportError``) loses nothing that was stored."""
        if request.url.path.endswith(WRITES) and self._fault("write_not_sent"):
            raise httpx.ConnectError("emulated: no connection", request=request)
        try:
            with self.desk.store.transaction(httpx.TransportError):
                return self._handled(request)
        except Locked:
            request_id = _request_id(request)
            busy = _error(Refused("BUSY"), request.method == "POST", request_id)
            return _response(busy, request_id)

    def _handled(self, request: httpx.Request) -> httpx.Response:
        if "rate_limit" in self.faults:  # the web server, before PHP
            return httpx.Response(429, headers={"Retry-After": "1"}, text="Too Many Requests")
        if "html_answers" in self.faults:
            return httpx.Response(200, html="<html><body>Fatal error: secret detail</body></html>")
        route = None if "bridge_missing" in self.faults else self._route(request.url.path)
        if route is None:
            return httpx.Response(400, text="URL not supported")
        request_id = _request_id(request)
        writing = request.method == "POST"
        try:
            answer = self._answer(request, route)
        except Broken as broken:
            return httpx.Response(broken.status, html="<b>Fatal error</b>: Allowed memory size")
        except Refused as refusal:
            answer = _error(refusal, writing, request_id)
        except (ValidationError, ValueError):
            answer = _error(Refused("VALIDATION_ERROR"), writing, request_id)
        return _response(answer, request_id)

    def _answer(self, request: httpx.Request, route: Route) -> Answer:
        """The order of the checks is the contract's (section 4)."""
        testing = route.path.startswith("/__test__/")
        key = self._key_of(request, testing)
        self.requests.append((request.method, route.path, key))
        allowed, handler = _of_method(request, route)
        if key not in allowed:
            raise Refused("KEY_NOT_ALLOWED")
        if self._fault("server_error"):
            raise Refused("INTERNAL_ERROR")
        return handler(Call(request, key, route.ids))

    def _key_of(self, request: httpx.Request, testing: bool) -> str:
        """The test key opens only the test endpoints, and nothing else opens them."""
        sent = request.headers.get("X-API-Key", "").encode()
        same = (k for k, v in self.keys.items() if secrets.compare_digest(v.encode(), sent))
        key = next(same, "").removesuffix("_next")
        if testing:
            if key != "test" or not self.test_mode:
                raise Refused("NOT_FOUND")
        elif key in ("", "test"):
            raise Refused("UNAUTHORIZED")
        return key

    def _route(self, address: str) -> Route | None:
        path = next((address[len(r) :] for r in ROOTS if address.startswith(f"{r}/")), None)
        if path is None:  # osTicket itself: no plugin serves this address
            return None
        for pattern, methods in self._routes:
            found = pattern.fullmatch(path)
            if found:
                return Route(path, methods, found.groups())
        return Route(path, {}, ())

    def _product_routes(self) -> list[tuple[re.Pattern[str], Any]]:
        reading, action = frozenset({"reading"}), frozenset({"action"})
        both, one = reading | action, "/tickets/([1-9][0-9]*)"
        table: dict[str, Methods] = {
            "/health": {"GET": (both, self._health)},
            "/changes": {"GET": (reading, self._changes)},
            "/tickets": {"GET": (reading, self._by_number)},
            **self._search_routes(),
            one: {"GET": (reading, self._ticket)},
            f"{one}/entries": {"GET": (reading, self._entries)},
            f"{one}/version": {"GET": (reading, self._version)},
            f"{one}/events": {"GET": (reading, self._events)},
            f"{one}/note-marks": {"GET": (reading, self._marks)},
            f"{one}/history": {"GET": (reading, self._history)},
            "/attachments/([1-9][0-9]*)": {"GET": (reading, self._attachment)},
            "/knowledge": {"GET": (reading, self._knowledge)},
            "/templates": {"GET": (reading, self._templates)},
            "/directory": {"GET": (reading, self._directory)},
            f"{one}/notes": {"POST": (reading, self._note)},
            f"{one}/metadata": {"POST": (both, self._metadata)},
            f"{one}/reply-context": {"POST": (both, self._reply_context)},
            f"{one}/replies": {"POST": (action, self._reply)},
            f"{one}/replies/lookup": {"POST": (action, self._lookup)},
        }
        return [(re.compile(pattern), methods) for pattern, methods in table.items()]

    def _search_routes(self) -> dict[str, Methods]:
        if "contract_1_0" in self.faults:
            return {}
        reading = frozenset({"reading"})
        return {
            "/tickets/search": {"POST": (reading, self._search)},
            "/tickets/search/counts": {"POST": (reading, self._counts)},
        }

    def _test_routes(self) -> list[tuple[re.Pattern[str], Any]]:
        test, own = frozenset({"test"}), TestEndpoints(self.desk)
        one, run = "/__test__/tickets/([1-9][0-9]*)", "/__test__/runs/([a-z0-9]{8,32})"
        table: dict[str, Methods] = {
            "/__test__/health": {"GET": (test, lambda _: (200, {"ok": True, "test_mode": True}))},
            "/__test__/seed": {"POST": (test, own.seed)},
            f"{one}/customer-message": {"POST": (test, own.customer_message)},
            f"{one}/staff-action": {"POST": (test, own.staff_action)},
            "/__test__/entries/([1-9][0-9]*)/stored": {"GET": (test, own.stored)},
            run: {"GET": (test, own.run), "DELETE": (test, own.remove)},
        }
        return [(re.compile(pattern), methods) for pattern, methods in table.items()]


def emulator_from_settings(settings: EmulatorSettings) -> BridgeEmulator:
    emulator = BridgeEmulator(settings)
    if settings.data_file is not None or settings.knowledge_file is not None:
        from .fixtures import load_file

        load_file(emulator, settings.data_file, settings.knowledge_file)
    return emulator


__all__ = ["BASE_URL", "FAULTS", "BridgeEmulator", "emulator_from_settings"]
