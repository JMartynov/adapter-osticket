"""Field changes (contract, section 7 "metadata"). Off by default: a field is changed only if it is
enabled in the connector **and** in the bridge, and a person approved exactly this change."""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from saf_adapter_sdk import (
    AdapterError,
    CapabilityNotSupportedError,
    ChangeDisplay,
    ChangeNotPossibleError,
    FieldChange,
    MetadataChangeRequest,
    MetadataField,
    MetadataPatch,
    MetadataPlan,
    SilentWriteFailureError,
    StaleContextError,
    StillAllowed,
    WriteResult,
)

from . import wire
from .bridge import Bridge, is_id, ticket_path
from .client import BridgeClient, before_the_write
from .errors import BRIDGE_FIELDS, FIELDS, SWITCHES, translated

PLAN_ATTEMPTS = 3


def utc_seconds(moment: datetime) -> str:
    """Rounded down: an approval never lasts longer than the person allowed."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def expired(not_after: datetime) -> bool:
    return datetime.now(UTC) >= not_after.replace(microsecond=0)


class FieldChanges:
    def __init__(self, bridge: Bridge, enabled: Collection[str]) -> None:
        self._bridge = bridge
        self._enabled = frozenset(SWITCHES[name] for name in enabled)

    async def fields(self) -> frozenset[MetadataField]:
        remote = (await self._bridge.health()).capabilities.apply_fields
        return self._enabled & {SWITCHES[name] for name in remote if name in SWITCHES}

    async def plan(self, ticket_id: str, patch: MetadataPatch) -> MetadataPlan:
        """Asks the bridge what it would do; works while applying is off."""
        path = ticket_path(ticket_id)
        wanted: dict[str, Any] = patch.model_dump(exclude_none=True)
        refused = _not_enabled(wanted, await self.fields())
        known = {BRIDGE_FIELDS[n]: str(v) for n, v in wanted.items() if n in BRIDGE_FIELDS}
        to_set = {name: int(value) for name, value in known.items() if is_id(value)}
        if len(to_set) < len(known):
            refused.append("target_not_available")
        if not to_set:
            version = (
                await self._bridge.reading.get(f"{path}/version", wire.TicketVersion)
            ).version_token
            return MetadataPlan(ticket_id=ticket_id, version_token=version, refused=tuple(refused))
        result = await self._dry_run(path, to_set)
        refused += map(translated, result.refused)
        return MetadataPlan(
            ticket_id=ticket_id,
            version_token=result.new_version,
            changes=tuple(_change(c) for c in result.changes),
            refused=tuple(dict.fromkeys(refused)),
        )

    async def describe(self, ticket_id: str, changes: Sequence[FieldChange]) -> ChangeDisplay:
        """For the approver's screen: needs the action key, because only it may see names."""
        action = await self._bridge.action()
        to_set = {BRIDGE_FIELDS[c.field]: int(c.new_value) for c in changes if is_id(c.new_value)}
        result = await self._dry_run(ticket_path(ticket_id), to_set, action)
        health = await self._bridge.action_health()
        basis = self._test_basis(health)
        states = await self._states(changes)
        return ChangeDisplay(
            system_id=health.installation_id,
            status_states=states,
            is_test_target=basis is not None,
            test_target_basis=basis,
            system=self._bridge.address,
            staff_names=result.staff_names,
        )

    async def _states(self, changes: Iterable[FieldChange]) -> dict[str, Literal["open", "closed"]]:
        """Of the present and the new status; an archived one counts as closed."""
        if not any(change.field == "status_ref" for change in changes):
            return {}
        found = (await self._bridge.reading.get("/directory", wire.Directory)).statuses
        return {str(s.id): "open" if s.state == "open" else "closed" for s in found}

    def _test_basis(self, health: wire.Health) -> str | None:
        if self._bridge.connection().emulator:
            return "test_system:emulator"
        return "test_system:osticket_test_mode" if health.test_mode else None

    async def _check_test_target(self, test_only: bool) -> None:
        """A real osTicket is changed only in test mode, whatever the core's settings say, until the
        owner decides otherwise. Read from the connection in use, not from a setting."""
        checked = test_only or not self._bridge.connection().emulator
        if checked and self._test_basis(await self._bridge.action_health()) is None:
            raise ChangeNotPossibleError("not_a_test_target")

    async def _dry_run(
        self, path: str, to_set: dict[str, int], client: BridgeClient | None = None
    ) -> wire.MetadataResult:
        reading = self._bridge.reading
        for attempt in range(1, PLAN_ATTEMPTS + 1):
            version = (await reading.get(f"{path}/version", wire.TicketVersion)).version_token
            body = {
                "mode": "dry_run",
                "expected_version": version,
                "correlation_id": f"saf-plan-{uuid.uuid4().hex}",
                "set": to_set,
            }
            try:
                return await (client or reading).ask(f"{path}/metadata", wire.MetadataResult, body)
            except StaleContextError:  # somebody wrote between the two requests
                if attempt == PLAN_ATTEMPTS:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    async def apply(
        self, request: MetadataChangeRequest, still_allowed: StillAllowed | None = None
    ) -> WriteResult:
        path = ticket_path(request.ticket_id)
        with before_the_write():
            _require_enabled(request, await self.fields())
            _check_values(request)
            body = _apply_body(request)
            action = await self._bridge.action()
            await self._check_test_target(request.test_only)

        def before() -> None:  # directly before writing; the bridge checks the time too
            if expired(request.not_after):
                raise ChangeNotPossibleError("approval_expired")
            if still_allowed is not None:
                still_allowed()

        result = await action.write(f"{path}/metadata", wire.MetadataResult, body, before=before)
        await self._confirm(path, request, body["set"], result)
        return WriteResult(
            ok=True,
            ticket_id=request.ticket_id,
            correlation_id=request.correlation_id,
            new_version=result.new_version,
        )

    async def _confirm(
        self,
        path: str,
        request: MetadataChangeRequest,
        to_set: dict[str, int],
        result: wire.MetadataResult,
    ) -> None:
        """The contract's own proof: a dry run of the same values has nothing left to change."""
        cid = request.correlation_id
        try:
            left = (await self._dry_run(path, to_set)).changes
        except AdapterError as exc:
            raise SilentWriteFailureError(
                f"change sent but not confirmed: {type(exc).__name__} (correlation_id={cid})"
            ) from exc
        same_version = result.new_version == request.expected_version
        if any((result.dry_run, left, same_version)):
            raise SilentWriteFailureError(
                f"change acknowledged but not visible (correlation_id={cid})"
            )


def _change(raw: wire.FieldValue) -> FieldChange:
    old = None if raw.from_ is None else str(raw.from_)
    return FieldChange(field=FIELDS[raw.field], old_value=old, new_value=str(raw.to))


def _not_enabled(names: Iterable[str], allowed: Collection[str]) -> list[str]:
    return [f"field_not_enabled:{name}" for name in names if name not in allowed]


def _require_enabled(request: MetadataChangeRequest, allowed: Collection[str]) -> None:
    if not allowed:
        raise CapabilityNotSupportedError("field changes are switched off")
    refused = _not_enabled((c.field for c in request.changes), allowed)
    if refused:
        raise ChangeNotPossibleError(*refused)


def _check_values(request: MetadataChangeRequest) -> None:
    """A value that osTicket cannot have is refused here: it can equal no value of the ticket."""
    if any(not is_id(c.new_value) for c in request.changes):
        raise ChangeNotPossibleError("target_not_available")
    old_values = [c.old_value for c in request.changes if c.old_value is not None]
    if not all(map(is_id, old_values)):
        raise StaleContextError(request.expected_version, "another old value")


def _apply_body(request: MetadataChangeRequest) -> dict[str, Any]:
    return {
        "mode": "apply",
        "expected_version": request.expected_version,
        "correlation_id": request.correlation_id,
        "set": {BRIDGE_FIELDS[c.field]: int(c.new_value) for c in request.changes},
        "expected_from": {
            BRIDGE_FIELDS[c.field]: None if c.old_value is None else int(c.old_value)
            for c in request.changes
        },
        "not_after": utc_seconds(request.not_after),
    }


__all__ = ["FieldChanges", "expired", "utc_seconds"]
