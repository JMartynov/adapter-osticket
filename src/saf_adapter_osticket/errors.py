"""The bridge's refusals as errors of the adapter interface (contract, section 4 "Errors")."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from saf_adapter_sdk import (
    AdapterError,
    AuthError,
    CapabilityNotSupportedError,
    ChangeNotPossibleError,
    MetadataField,
    NotFoundError,
    RateLimitError,
    ReplyNotPossibleError,
    StaleContextError,
    TransientNetworkError,
    ValidationAdapterError,
    WriteTimeoutUnknownOutcome,
)

#: Field of the bridge → field of the adapter interface. The table stands in the contract.
FIELDS: Mapping[str, MetadataField] = {
    "status_id": "status_ref",
    "priority_id": "priority_ref",
    "department_id": "group_ref",
    "staff_id": "assigned_staff_ref",
    "team_id": "assigned_team_ref",
}
BRIDGE_FIELDS: Mapping[str, str] = {name: field for field, name in FIELDS.items()}
#: Setting of bridge and connector → field of the adapter interface.
SWITCHES: Mapping[str, MetadataField] = {
    field.removesuffix("_id"): name for field, name in FIELDS.items()
}
_LABEL = re.compile(r"[A-Za-z][A-Za-z0-9_.:+-]{0,63}")
_AUTH = frozenset({"UNAUTHORIZED", "FORBIDDEN_IP", "HTTPS_REQUIRED", "KEY_NOT_ALLOWED"})
DEFAULT_RETRY_SEC = 1.0
#: The same search would take as long again, so it is not repeated (contract, "Text search").
SEARCH_TIMEOUT = "SEARCH_TIMEOUT"


class TestEndpointGuardError(AuthError):
    """A simulation was refused before its first request: the address is no test system."""

    __test__ = False  # not a test class


class SearchTimeoutError(ValidationAdapterError):
    """The text search took too long; the text itself was not refused."""


class TestModeDisabledError(AuthError):
    """The osTicket at this address offers no test endpoints; nothing was written. Access refused:
    ``ticket-sim`` with its own agent stops the whole run."""

    __test__ = False


@dataclass(frozen=True)
class Refusal:
    """An answer with ``ok: false``. The bridge's message is never shown or logged."""

    status: int
    code: str
    reasons: tuple[str, ...] = ()
    stored: str | None = None
    retry_after: float = DEFAULT_RETRY_SEC

    @property
    def failed(self) -> bool:
        """The server broke down; ``BUSY`` is a refusal although its status is 503."""
        return self.status >= 500 and self.code != "BUSY"

    @classmethod
    def of(cls, status: int, body: Mapping[str, Any], retry_after: float) -> Refusal:
        code, reasons = body.get("error_code"), body.get("reasons")
        return cls(
            status,
            code if isinstance(code, str) and _LABEL.fullmatch(code) else "UNKNOWN",
            labels(reasons if isinstance(reasons, list) else []),
            stored=body["stored"] if isinstance(body.get("stored"), str) else None,
            retry_after=retry_after,
        )


def labels(values: Sequence[object]) -> tuple[str, ...]:
    """Only short labels: anything else could carry text of a ticket."""
    return tuple(v for v in values if isinstance(v, str) and _LABEL.fullmatch(v))


def translated(reason: str) -> str:
    """``field_not_enabled:priority_id`` → ``field_not_enabled:priority_ref``."""
    label, colon, field = reason.partition(":")
    return f"{label}{colon}{FIELDS.get(field, field)}"


def read_error(refusal: Refusal) -> AdapterError:
    """A request that changes nothing was refused."""
    if refusal.code == SEARCH_TIMEOUT:
        return SearchTimeoutError("the text search took too long; use rarer or more words")
    if refusal.failed or refusal.code == "INTERNAL_ERROR":
        return TransientNetworkError(f"bridge error {refusal.status}")
    return _refused(refusal, "")


def write_error(refusal: Refusal, correlation_id: str, expected_version: str) -> AdapterError:
    """``stored: "no"`` is the only proof that a refused or failed write left nothing behind."""
    if refusal.stored != "no":
        return WriteTimeoutUnknownOutcome(correlation_id or "-")
    if refusal.failed:
        return TransientNetworkError(f"bridge error {refusal.status}, nothing stored")
    return _refused(refusal, expected_version)


def _refused(refusal: Refusal, expected_version: str) -> AdapterError:
    code, reasons = refusal.code, refusal.reasons
    if code in _AUTH:
        return AuthError(f"the bridge refused the request ({code})")
    if code in ("BUSY", "RATE_LIMITED"):
        return RateLimitError(retry_after_sec=refusal.retry_after)
    simple: dict[str, AdapterError] = {
        "FEATURE_DISABLED": CapabilityNotSupportedError("switched off in the bridge"),
        "NOT_FOUND": NotFoundError("osticket object not found"),
        "STALE_CONTEXT": StaleContextError(expected_version, "changed"),
        "REPLY_NOT_POSSIBLE": ReplyNotPossibleError(reasons[0] if reasons else "refused"),
        "TEXT_NOT_STORABLE": ReplyNotPossibleError("text_not_storable"),
        "ACTION_NOT_POSSIBLE": ChangeNotPossibleError(*map(translated, reasons or ("refused",))),
    }
    detail = f": {', '.join(reasons)}" if reasons else ""
    return simple.get(code) or ValidationAdapterError(f"the bridge refused ({code}){detail}")
