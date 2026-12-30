"""Settings of the osTicket plugin, validated by the plugin itself (ADR-012 rule 4).

The core passes ``adapter.settings`` unchanged. Keys are never part of the settings: they name the
environment variables that hold them. No osTicket version is configured: the connector reads
version and capabilities from the bridge's ``/health``.
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import SplitResult, urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic_core import ErrorDetails
from saf_adapter_sdk import AuthError, RateLimitProfile, ValidationAdapterError

READING_KEY_ENV = "OSTICKET_READING_KEY"
ACTION_KEY_ENV = "OSTICKET_ACTION_KEY"
API_ROOT = re.compile(r"/ai-bridge/v1\Z")
KEY = re.compile(r"[A-Za-z0-9_-]{43,128}")
ENV_NAME = r"^[A-Z][A-Z0-9_]{0,63}$"
OsTicketVersion = Literal["1.18.5", "1.17.9", "1.18.1", "1.16.6"]
#: ``staff``: the approval screen shows the person's name (docs/osticket-workflows.md, decision 3).
ApplyField = Literal["status", "priority", "department", "team", "staff"]


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class EmulatorSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Cases in the format of ``generic_suite_v1.jsonl``.
    data_file: Path | None = None
    #: SQLite file that keeps the emulator's state between runs.
    data_db: Path | None = None
    knowledge_file: Path | None = None
    faults: tuple[str, ...] = ()
    #: Which osTicket the emulator imitates; the differences are small (contract, section 8).
    osticket_version: OsTicketVersion = "1.18.5"
    #: The bridge's own switches, off as after its installation.
    customer_replies: bool = False
    hold_field: bool = False
    #: As on a test stand: the bridge offers its test endpoints.
    test_mode: bool = True
    apply_fields: tuple[Literal["status", "priority", "department", "staff", "team"], ...] = ()

    @model_validator(mode="after")
    def _one_source(self) -> EmulatorSettings:
        if self.data_file is not None and self.data_db is not None:
            raise ValueError("set data_file or data_db, not both")
        return self


FieldLabel = Annotated[str, Field(pattern=r"^[^\W_][^\n\r<>:]{0,59}$")]
DepartmentId = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,17}$")]


class CustomerReplySettings(BaseModel):
    """Its presence is the connector's switch; the bridge has its own (core ADR-013)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Customer ids (``user_id``) that test runs may write to, only on a system in test mode.
    test_recipients: frozenset[str] = frozenset()


class OsTicketSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["emulator", "live"] = "emulator"
    #: ``https://<helpdesk>/api/ai-bridge/v1`` or ``https://<helpdesk>/api/http.php/ai-bridge/v1``.
    bridge_url: str | None = None
    reading_key_env: str = Field(default=READING_KEY_ENV, pattern=ENV_NAME)
    #: Key for approved actions. Set the variable only in the approver's process, never where a
    #: model or the MCP server runs (core ADR-013). It is read only if replies or field changes are
    #: configured, and only when the first of them needs it.
    action_key_env: str = Field(default=ACTION_KEY_ENV, pattern=ENV_NAME)
    #: Off only for a test stand on this computer.
    verify_tls: bool = True
    #: Certificate of a private authority (PEM).
    ca_file: Path | None = None
    emulator: EmulatorSettings = EmulatorSettings()
    #: The connector's own switch for field changes. Only a field that is also enabled in the
    #: bridge is ever changed.
    apply_fields: tuple[ApplyField, ...] = ()
    #: ``None``: replies are off.
    customer_replies: CustomerReplySettings | None = None
    #: ``installation_id`` of the bridge's ``/health``; another one is refused. Required for
    #: replies and field changes: they must never reach another helpdesk.
    installation_id: str | None = Field(default=None, min_length=1, max_length=128)
    #: Download attachments when the core asks for one.
    attachment_downloads_enabled: bool = False
    #: Where the first poll starts. ``None``: all tickets are read.
    changes_since: AwareDatetime | None = None
    #: Newest messages of a ticket that the core's safety rules read. A ticket with more goes to a
    #: person. The model gets at most 200 of them, whatever is set here.
    max_messages: int = Field(default=2000, ge=200, le=2000)
    #: A ticket with filled form fields that the bridge does not send. Their number stands among the
    #: ticket's fields. ``person`` [proposed]: the core also gives the ticket to a person, because
    #: its rules did not see everything. ``hint``: only the number is shown.
    omitted_fields: Literal["hint", "person"] = "person"
    #: Form fields that customers fill in: name in osTicket -> label for the reader. Only these are
    #: shown as the customer's text: the bridge tells neither whether a field is internal nor its
    #: label. Name here no field that only staff see.
    customer_fields: dict[str, FieldLabel] = Field(default_factory=dict)
    #: Access scope of each department id. Empty: ``acl_scope`` of a ticket stays empty. A
    #: department that is missing in a filled table gets a scope that nobody has.
    department_scopes: dict[DepartmentId, str] = Field(default_factory=dict)
    #: Scope of articles that osTicket does not show to customers.
    internal_knowledge_scope: str = Field(default="osticket-internal", min_length=1, max_length=64)
    reconcile_window_sec: int = Field(default=180, gt=0)
    rate_limit: RateLimitProfile = RateLimitProfile(
        requests_per_window=20, window_sec=10, max_concurrent_requests=3
    )
    #: Longest wait for a connection and for each part of an answer. A whole request except a
    #: download may take 40 seconds more (``client.TRANSFER_SEC``).
    timeout_sec: float = Field(default=20.0, gt=0, allow_inf_nan=False)
    get_max_attempts: int = Field(default=3, ge=1, le=10)
    max_retry_wait_sec: float = Field(default=10.0, ge=0)

    @model_validator(mode="after")
    def _consistent(self) -> OsTicketSettings:
        if self.reading_key_env == self.action_key_env:
            raise ValueError("the two keys need two variables")
        return self

    def what_is_read(self) -> dict[str, Any]:
        """The settings that decide which data a run gets. Never a key, an address or a path: the
        hash of these values is stored with each run."""
        return {
            "customer_fields": self.customer_fields,
            "omitted_fields": self.omitted_fields,
            "max_messages": self.max_messages,
            "department_scopes": self.department_scopes,
            "internal_knowledge_scope": self.internal_knowledge_scope,
            "attachment_downloads": self.attachment_downloads_enabled,
        }

    @property
    def acts_after_approval(self) -> bool:
        return bool(self.apply_fields) or self.customer_replies is not None

    @model_validator(mode="after")
    def _one_helpdesk(self) -> OsTicketSettings:
        # The emulator is made in this process, with a new id each time.
        needed = self.mode == "live" and self.acts_after_approval
        if needed and self.installation_id is None:
            raise ValueError("customer_replies and apply_fields need installation_id")
        return self

    @model_validator(mode="after")
    def _address(self) -> OsTicketSettings:
        if self.mode == "live":
            check_bridge_url(self.bridge_url or "", self.verify_tls)
        elif self.bridge_url is not None:
            raise ValueError("bridge_url belongs to mode live")
        return self


def _is_only_the_bridge(parts: SplitResult) -> bool:
    extra = (parts.username, parts.password, parts.query, parts.fragment)
    if not parts.hostname or any(extra):
        return False
    return API_ROOT.search(parts.path.rstrip("/")) is not None


def _is_protected(parts: SplitResult, verify_tls: bool) -> bool:
    """Encrypted to a checked host, or not leaving this computer."""
    if is_loopback(str(parts.hostname)):
        return parts.scheme in ("http", "https")
    return verify_tls and parts.scheme == "https"


def check_bridge_url(url: str, verify_tls: bool = True) -> None:
    """The key goes only to the bridge, and over a network only encrypted and to a checked host."""
    parts = urlsplit(url)
    if not _is_only_the_bridge(parts):
        raise ValueError("bridge_url must end with /ai-bridge/v1")
    if not _is_protected(parts, verify_tls):
        raise ValueError("bridge_url needs https with a checked certificate")


def _place(error: ErrorDetails) -> str:
    return ".".join(str(part) for part in error["loc"]) or error["msg"]


def parse_settings(config: Mapping[str, Any]) -> OsTicketSettings:
    """The values are not part of the error: one of them could be a key in the wrong place."""
    try:
        return OsTicketSettings.model_validate(dict(config))
    except ValidationError as exc:
        places = ", ".join(map(_place, exc.errors()))
        raise ValidationAdapterError(f"invalid osticket adapter settings: {places}") from None


def _key(name: str) -> str:
    """Empty if the variable is not set."""
    key = os.environ.get(name, "")
    if key and not KEY.fullmatch(key):
        raise AuthError(f"{name} does not hold a key of 43 to 128 letters, digits, _ or -")
    return key


def read_reading_key(settings: OsTicketSettings) -> str:
    key = _key(settings.reading_key_env)
    if not key:
        raise AuthError(f"environment variable {settings.reading_key_env} is not set")
    return key


def read_action_key(settings: OsTicketSettings, reading_key: str) -> str | None:
    """``None`` where the variable is not set, as in the process that prepares a reply."""
    key = _key(settings.action_key_env)
    if key == reading_key:
        raise AuthError("the reading key and the action key must differ")
    return key or None
