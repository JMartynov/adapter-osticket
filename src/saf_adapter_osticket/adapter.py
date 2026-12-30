"""``TicketSystemAdapter`` for osTicket through ``osticket-ai-bridge`` (entry point
``osticket``). One connector for every supported version: it asks the bridge what it can do."""

from __future__ import annotations

import logging
import re
import ssl
import unicodedata
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from saf_adapter_sdk import (
    AdapterCapabilities,
    AdapterError,
    CanonicalAuditEvent,
    CanonicalCustomerContext,
    CanonicalDirectory,
    CanonicalKnowledgeItem,
    CanonicalTemplate,
    CanonicalTicketBundle,
    CapabilityNotSupportedError,
    ChangeBatch,
    ChangeDisplay,
    ChangedTicket,
    ConnectionFacts,
    FieldChange,
    MetadataChangeRequest,
    MetadataPatch,
    MetadataPlan,
    NoteRef,
    NotFoundError,
    RateLimitProfile,
    RelatedTicket,
    ReplyContext,
    ReplyLookup,
    ReplyNotPossibleError,
    ReplyRef,
    ReplyRequest,
    SilentWriteFailureError,
    StaleContextError,
    StatusCount,
    StillAllowed,
    TicketPage,
    TicketQuery,
    TicketSummaries,
    TicketSummary,
    TransientNetworkError,
    ValidationAdapterError,
    WriteResult,
    settings_hash,
    trim_bundle,
)

from . import SAF_SDK_API_MAJOR, mapper, wire
from .bridge import Bridge, is_id, ticket_path
from .changes import FieldChanges, utc_seconds
from .client import TRANSFER_SEC, BridgeClient, Limiter, Retries, no_cookies
from .config import (
    ACTION_KEY_ENV,
    OsTicketSettings,
    parse_settings,
    read_action_key,
    read_reading_key,
)
from .errors import labels
from .replies import Conversation, CustomerReplies
from .search import Search

__all__ = ["SAF_SDK_API_MAJOR", "OsTicketAdapter", "create_adapter"]

log = logging.getLogger(__name__)
#: ``None``: this process has no key for approved actions.
OpenAction = Callable[[], httpx.AsyncClient | None]
PAGE = 100
#: Replies need every entry; a longer conversation is for a person.
MAX_CONVERSATION_ENTRIES = 2000
READ_ATTEMPTS = 3
#: Tickets read only for their department, for one list. With the few other requests for the same
#: answer that is two windows of the default ``rate_limit``, so nobody waits longer than one.
MAX_SCOPE_READS = 34
MAX_LIST_PAGES = 1000
CORRELATION_ID = re.compile(r"[A-Za-z0-9._:-]{8,128}")
_VERSION = re.compile(r"v1-[0-9a-f]{16,64}")
NOTE_TITLE = "AI agent"


def clean_note(text: str) -> str:
    """The bridge refuses control characters; in a note for colleagues they are left out."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs"))


#: More are not read: shown by their ids only, or only counted where departments have scopes.
MAX_MERGED_READS = 3


class OsTicketAdapter:
    """Reads tickets, writes internal notes, and, when switched on, applies approved changes."""

    #: Tickets for one page of ``pull_changes``; tests need small ones.
    changes_page = PAGE

    def __init__(self, settings: OsTicketSettings, bridge: Bridge) -> None:
        self.settings = settings
        self.bridge = bridge
        self._http = bridge.reading
        self._changes = FieldChanges(bridge, settings.apply_fields)
        self._replies = CustomerReplies(
            bridge, settings.customer_replies, self._conversation, settings
        )
        self._search = Search(bridge, settings.department_scopes)

    def sending_key_variables(self) -> tuple[str, ...]:
        """The core's MCP server does not start where one of these is set. The name
        counts also while replies and field changes are off: the key can act at the helpdesk."""
        names = {self.settings.action_key_env, ACTION_KEY_ENV}  # one is easily left after renaming
        return tuple(sorted(names - {self.settings.reading_key_env}))

    # ------------------------------------------------------------------ capabilities
    async def get_capabilities(self) -> AdapterCapabilities:
        health = await self.bridge.health()
        if health.warnings:
            log.warning("osticket bridge warnings: %s", ", ".join(labels(health.warnings)))
        offered = health.capabilities
        bot = health.bot_staff_id
        return AdapterCapabilities(
            supports_webhooks="none",
            supports_incremental_cursor=True,
            supports_internal_notes=offered.notes,
            supports_structured_timeline=True,
            supports_customer_context=False,
            supports_knowledge_write=False,
            supports_correlation_anchor=True,
            supports_optimistic_concurrency=True,
            supports_hard_abort_timeout=False,
            reconcile_window_sec=self.settings.reconcile_window_sec,
            bot_actor_ref=None if bot is None else f"staff:{bot}",
            rate_limit_profile=self.settings.rate_limit,
            supports_customer_replies=await self._replies.enabled(),
            metadata_apply_fields=await self._changes.fields(),
            unstorable_characters=await self.bridge.unstorable(),
            supports_ticket_finder=offered.ticket_number_lookup and offered.history,
            supports_ticket_search=offered.ticket_search,
            ticket_list_updated="last_contact",  # see search.py
            helpdesk_plugin_version=health.bridge_version or None,
            settings_sha256=settings_hash(self.settings.what_is_read()),
        )

    # ------------------------------------------------------------------ reads
    async def pull_changes(self, cursor: str | None) -> ChangeBatch:
        params: dict[str, str | int] = {"limit": self.changes_page}
        if cursor:
            params["cursor"] = cursor
        elif self.settings.changes_since is not None:
            params["since"] = utc_seconds(self.settings.changes_since)
        page = await self._http.get("/changes", wire.ChangePage, params)
        items = [
            ChangedTicket(
                ticket_id=str(c.ticket_id),
                updated_at=c.changed_at,
                version_token=c.version_token,
            )
            for c in page.items
        ]
        return ChangeBatch(items=items, next_cursor=page.next_cursor, has_more=page.has_more)

    async def _read(self, ticket_id: str, max_entries: int) -> tuple[Conversation, int]:
        """The ticket with its newest entries, all pages from the same version, and how many
        older entries were left out."""
        path = ticket_path(ticket_id)
        for _ in range(READ_ATTEMPTS):
            detail = await self._http.get(path, wire.TicketDetail, {"limit": PAGE})
            entries = await self._older_entries(path, detail, max_entries)
            if entries is not None:
                omitted = detail.older_entries_omitted + len(detail.entries) - len(entries)
                return Conversation(detail, entries), max(omitted, 0)
        raise TransientNetworkError("the ticket changes while it is read")

    async def _older_entries(
        self, path: str, detail: wire.TicketDetail, max_entries: int
    ) -> list[wire.Entry] | None:
        """``None``: the ticket changed between two pages."""
        entries = list(detail.entries)
        more = detail.older_entries_omitted > 0 and bool(entries)
        while more and len(entries) < max_entries:
            before = min(e.entry_id for e in entries)
            limit = min(PAGE, max_entries - len(entries))
            params: dict[str, str | int] = {"before": before, "limit": limit}
            page = await self._http.get(f"{path}/entries", wire.EntryPage, params)
            if page.version_token != detail.ticket.version_token:
                return None
            more = page.has_more and _leads_further(page, before)
            entries = [*page.entries, *entries]
        return entries

    async def _conversation(self, ticket_id: str) -> Conversation:
        """Complete, or refused: a check of a part would prove nothing."""
        talk, omitted = await self._read(ticket_id, MAX_CONVERSATION_ENTRIES)
        is_cut = talk.detail.ticket.is_text_missing or any(e.body_truncated for e in talk.entries)
        if omitted or is_cut:
            raise ReplyNotPossibleError("conversation_too_long")
        return talk

    async def get_ticket_bundle(self, ticket_id: str) -> CanonicalTicketBundle:
        talk, omitted = await self._read(ticket_id, self.settings.max_messages)
        bundle = mapper.bundle(talk.detail, talk.entries, omitted, self.settings)
        merged = await self._merged_tickets(bundle.related)
        shown = mapper.shown_related(bundle, merged, self.settings.department_scopes)
        whole = bundle.untrimmed and bundle.untrimmed.model_copy(update=shown)
        return trim_bundle(bundle.model_copy(update={**shown, "untrimmed": whole}))

    async def _merged_tickets(self, related: Iterable[RelatedTicket]) -> dict[str, wire.Ticket]:
        """The bridge names a related ticket by its id only. One request for each merged ticket,
        for its number and department; one that cannot be read now is missing."""
        merged = [r.ticket_id for r in related if r.relation != "linked"]
        found: dict[str, wire.Ticket] = {}
        for ticket_id in merged[:MAX_MERGED_READS]:
            try:
                other = await self._http.get(
                    ticket_path(ticket_id), wire.TicketDetail, {"limit": 1}
                )
            except AdapterError as error:
                log.warning("a merged ticket was not read: %s", type(error).__name__)
                break
            found[ticket_id] = other.ticket
        return found

    async def get_ticket_version(self, ticket_id: str) -> str:
        path = f"{ticket_path(ticket_id)}/version"
        return (await self._http.get(path, wire.TicketVersion)).version_token

    async def list_audit_events(
        self, ticket_id: str, since: datetime | str | None = None
    ) -> list[CanonicalAuditEvent]:
        cutoff = _moment(since)
        params: dict[str, str | int] = {"limit": PAGE}
        if cutoff is not None:
            params["since"] = utc_seconds(cutoff)
        path = f"{ticket_path(ticket_id)}/events"
        events: list[wire.Event] = []
        for _ in range(MAX_LIST_PAGES):
            page = await self._http.get(path, wire.EventPage, params)
            events += page.events
            if not (page.has_more and page.events):
                break
            params["after"] = page.events[-1].event_id
        return [
            mapper.audit_event(ticket_id, e)
            for e in events
            if cutoff is None or e.occurred_at > cutoff
        ]

    async def _marks(self, ticket_id: str, correlation_id: str | None) -> list[wire.NoteMark]:
        params = {} if correlation_id is None else {"correlation_id": correlation_id}
        path = f"{ticket_path(ticket_id)}/note-marks"
        return (await self._http.get(path, wire.NoteMarks, params)).notes

    async def find_note_by_correlation_id(
        self, ticket_id: str, correlation_id: str
    ) -> NoteRef | None:
        if not CORRELATION_ID.fullmatch(correlation_id):  # no note can have it
            await self.get_ticket_version(ticket_id)  # a missing ticket is still an error
            return None
        marks = await self._marks(ticket_id, correlation_id)
        found = next((m for m in marks if m.correlation_id == correlation_id), None)
        if found is None:
            return None
        return NoteRef(
            note_id=str(found.note_id),
            ticket_id=ticket_id,
            correlation_id=correlation_id,
            created_at=found.created_at,
        )

    async def list_note_correlation_ids(self, ticket_id: str) -> list[str]:
        """Optional read of the adapter interface (``NoteMarkerSource``)."""
        return [m.correlation_id for m in await self._marks(ticket_id, None)]

    async def list_knowledge(self, since: datetime | None = None) -> list[CanonicalKnowledgeItem]:
        params: dict[str, str | int] = {"limit": PAGE}
        if since is not None:
            params["since"] = utc_seconds(since)
        found: list[wire.Article] = []
        for _ in range(MAX_LIST_PAGES):
            page = await self._http.get("/knowledge", wire.KnowledgePage, params)
            found += page.items
            if not (page.has_more and page.items):
                break
            params["after"] = page.items[-1].faq_id
        scope = self.settings.internal_knowledge_scope
        return [mapper.article(a, scope) for a in found if since is None or a.updated_at > since]

    async def list_templates(self) -> list[CanonicalTemplate]:
        params: dict[str, str | int] = {"limit": PAGE}
        found: list[wire.Template] = []
        for _ in range(MAX_LIST_PAGES):
            page = await self._http.get("/templates", wire.TemplatePage, params)
            found += page.items
            if not (page.has_more and page.items):
                break
            params["after"] = page.items[-1].template_id
        return [mapper.template(t) for t in found]

    async def list_directory_and_acl(self) -> CanonicalDirectory:
        return mapper.directory(await self._http.get("/directory", wire.Directory))

    async def download_attachment_stream(self, attachment_id: str) -> AsyncIterator[bytes] | None:
        offered = self.settings.attachment_downloads_enabled
        if not (offered and (await self.bridge.health()).capabilities.attachments):
            return None
        if not is_id(attachment_id):
            raise NotFoundError("no such attachment")
        return self._http.download(f"/attachments/{attachment_id}")

    async def get_customer_context(
        self, ticket: CanonicalTicketBundle
    ) -> CanonicalCustomerContext | None:
        """osTicket has no deals or renewals; ``supports_customer_context`` is off."""
        return None

    # ------------------------------------------------------------------ finder (API 1.2)
    async def _require_finder(self) -> None:
        offered = (await self.bridge.health()).capabilities
        if not (offered.ticket_number_lookup and offered.history):
            raise CapabilityNotSupportedError("the bridge cannot search tickets")

    async def find_ticket_id(self, number: str) -> str | None:
        await self._require_finder()
        if not 1 <= len(number) <= 20:  # osTicket's numbers are at most that long
            return None
        found = (await self._http.get("/tickets", wire.TicketMatches, {"number": number})).items
        ids = {str(m.ticket_id) for m in found if m.number == number}
        return ids.pop() if len(ids) == 1 else None

    async def list_customer_tickets(
        self, ticket_id: str, limit: int = 10, *, acl_scopes: tuple[str, ...] | None = None
    ) -> list[TicketSummary]:
        """The bridge's list names no department and has no second page. So with a table of scopes
        and ``acl_scopes`` each ticket is read until ``limit`` visible ones are found."""
        await self._require_finder()
        limit = min(max(limit, 1), PAGE)
        scopes = self.settings.department_scopes
        is_filtered = bool(scopes) and acl_scopes is not None
        path = f"{ticket_path(ticket_id)}/history"
        asked = {"limit": PAGE if is_filtered else limit}
        page = await self._http.get(path, wire.TicketHistory, asked)
        others = [t for t in page.items if str(t.ticket_id) != ticket_id]
        if is_filtered:
            return await self._visible(others, page.has_more, limit, acl_scopes or ())
        found = [mapper.summary(t, is_scope_known=not scopes) for t in others[:limit]]
        return TicketSummaries(found, is_complete=not page.has_more or len(found) == limit)

    async def _visible(
        self,
        others: list[wire.HistoryItem],
        has_more: bool,
        limit: int,
        acl_scopes: tuple[str, ...],
    ) -> TicketSummaries:
        found: list[TicketSummary] = []
        if not set(acl_scopes) & set(self.settings.department_scopes.values()):
            return TicketSummaries()
        for ticket in others[:MAX_SCOPE_READS]:
            scope = await self._scope_of(str(ticket.ticket_id))
            if scope in acl_scopes:
                found.append(mapper.summary(ticket, scope))
            if len(found) == limit:
                return TicketSummaries(found)
        return TicketSummaries(found, is_complete=not has_more and len(others) <= MAX_SCOPE_READS)

    async def _scope_of(self, ticket_id: str) -> str | None:
        """``None``: deleted since, or no longer shown to this key."""
        try:
            read = await self._http.get(ticket_path(ticket_id), wire.TicketDetail, {"limit": 1})
        except NotFoundError:
            return None
        return mapper.acl_scope(read.ticket.department_id, self.settings.department_scopes)

    # ------------------------------------------------------------------ search (API 1.3)
    async def search_tickets(self, query: TicketQuery) -> TicketPage:
        return await self._search.page(query)

    async def count_tickets_by_status(self, query: TicketQuery) -> list[StatusCount]:
        return await self._search.counts(query)

    # ------------------------------------------------------------------ notes
    async def add_internal_note(
        self, ticket_id: str, body: str, correlation_id: str, expected_version: str | None = None
    ) -> WriteResult:
        """One POST. The bridge looks for the id, compares the version and stores the note under
        its ticket lock; separate requests for that would leave a gap between them."""
        path = ticket_path(ticket_id)
        _check_note_references(correlation_id, expected_version)
        text = clean_note(body)
        if not text.strip():
            raise ValidationAdapterError("the note is empty")
        payload = {
            "body": text,
            "correlation_id": correlation_id,
            "expected_version": expected_version,
            "title": NOTE_TITLE,
        }
        stored = await self._http.write(f"{path}/notes", wire.NoteResult, payload)
        if not stored.already_existed:
            await self._confirm_note(ticket_id, correlation_id, str(stored.note_id))
        return WriteResult(
            ok=True,
            note_id=str(stored.note_id),
            ticket_id=ticket_id,
            correlation_id=correlation_id,
            already_existed=stored.already_existed,
            new_version=stored.new_version,
            text_changed=stored.text_changed or text != body.replace("\r\n", "\n"),
        )

    async def _confirm_note(self, ticket_id: str, correlation_id: str, note_id: str) -> None:
        """An acknowledged note must be readable; everything else is an error for the caller."""
        try:
            found = await self.find_note_by_correlation_id(ticket_id, correlation_id)
        except AdapterError as exc:
            raise SilentWriteFailureError(
                f"note sent but not confirmed: {type(exc).__name__} "
                f"(correlation_id={correlation_id})"
            ) from exc
        if found is None or found.note_id != note_id:
            raise SilentWriteFailureError(
                f"note acknowledged but not readable (correlation_id={correlation_id})"
            )

    # ------------------------------------------------------------------ field changes
    async def update_metadata(
        self,
        ticket_id: str,
        patch: MetadataPatch,
        correlation_id: str,
        expected_version: str | None = None,
        mode: Literal["dry_run", "apply"] = "dry_run",
    ) -> WriteResult:
        if mode == "apply":  # it knows neither the old values nor the end of an approval
            raise CapabilityNotSupportedError("changes need an approval: apply_metadata_change")
        version = await self.get_ticket_version(ticket_id)
        if expected_version is not None and version != expected_version:
            raise StaleContextError(expected_version, version)
        return WriteResult(
            ok=True,
            ticket_id=ticket_id,
            correlation_id=correlation_id,
            new_version=version,
            dry_run=True,
        )

    async def plan_metadata_change(self, ticket_id: str, patch: MetadataPatch) -> MetadataPlan:
        return await self._changes.plan(ticket_id, patch)

    async def describe_metadata_change(
        self, ticket_id: str, changes: tuple[FieldChange, ...]
    ) -> ChangeDisplay:
        return await self._changes.describe(ticket_id, changes)

    async def apply_metadata_change(
        self, request: MetadataChangeRequest, still_allowed: StillAllowed | None = None
    ) -> WriteResult:
        return await self._changes.apply(request, still_allowed)

    # ------------------------------------------------------------------ customer replies
    async def get_reply_context(
        self, ticket_id: str, own_notes: Collection[str] = ()
    ) -> ReplyContext:
        return await self._replies.context(ticket_id, own_notes)

    async def send_customer_reply(
        self, request: ReplyRequest, still_allowed: StillAllowed | None = None
    ) -> ReplyRef:
        return await self._replies.send(request, still_allowed)

    async def find_customer_reply(self, lookup: ReplyLookup) -> ReplyRef | None:
        return await self._replies.find(lookup)

    def reply_connection(self) -> ConnectionFacts:
        return self.bridge.connection()

    async def aclose(self) -> None:
        await self.bridge.aclose()


def _leads_further(page: wire.EntryPage, before: int) -> bool:
    """A page that does not would be asked for again and again."""
    return bool(page.entries) and all(e.entry_id < before for e in page.entries)


def _check_note_references(correlation_id: str, expected_version: str | None) -> None:
    if not CORRELATION_ID.fullmatch(correlation_id):
        raise ValidationAdapterError("correlation_id must be 8 to 128 of A-Z a-z 0-9 . _ : -")
    if expected_version is not None and not _VERSION.fullmatch(expected_version):
        raise StaleContextError(expected_version, "a version of this helpdesk")


def _moment(value: datetime | str | None) -> datetime | None:
    if not isinstance(value, str):
        return value
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValidationAdapterError("since is no ISO 8601 time") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def live_http(settings: OsTicketSettings, key: str) -> httpx.AsyncClient:
    """Proxies from the environment are not used: they would see the key's requests."""
    verify: bool | ssl.SSLContext = settings.verify_tls
    if settings.verify_tls and settings.ca_file is not None:
        verify = ssl.create_default_context(cafile=str(settings.ca_file))
    return httpx.AsyncClient(
        base_url=(settings.bridge_url or "").rstrip("/"),
        headers={"X-API-Key": key},
        timeout=httpx.Timeout(settings.timeout_sec),
        verify=verify,
        cookies=no_cookies(),
        follow_redirects=False,
        trust_env=False,
    )


def build_bridge(
    settings: OsTicketSettings, reading: httpx.AsyncClient, open_action: OpenAction
) -> Bridge:
    rate: RateLimitProfile = settings.rate_limit
    limiter = Limiter(rate)  # shared: the limit counts for the helpdesk, not for a key

    def client(http: httpx.AsyncClient) -> BridgeClient:
        return BridgeClient(
            http,
            limiter=limiter,
            retries=Retries(settings.get_max_attempts, settings.max_retry_wait_sec),
            total_sec=settings.timeout_sec + TRANSFER_SEC,
        )

    def action() -> BridgeClient | None:
        http = open_action()
        return None if http is None else client(http)

    host = urlsplit(settings.bridge_url or "").netloc
    return Bridge(
        client(reading),
        action,
        installation_id=settings.installation_id,
        address=f"osTicket at {host}" if host else "osTicket emulator",
    )


def create_adapter(config: Mapping[str, Any]) -> OsTicketAdapter:
    """Entry point ``saf.adapters: osticket``."""
    settings = parse_settings(config)
    if settings.mode == "emulator":
        from .emulator.server import emulator_from_settings

        emulator = emulator_from_settings(settings.emulator)
        reading = emulator.http(owned=True)
        bridge = build_bridge(settings, reading, lambda: emulator.http("action"))
        return OsTicketAdapter(settings, bridge)
    reading_key = read_reading_key(settings)
    if not settings.verify_tls:
        log.warning("the certificate of the helpdesk is not checked (test stand)")

    def open_action() -> httpx.AsyncClient | None:
        if not settings.acts_after_approval:
            return None
        action_key = read_action_key(settings, reading_key)
        return live_http(settings, action_key) if action_key else None

    bridge = build_bridge(settings, live_http(settings, reading_key), open_action)
    return OsTicketAdapter(settings, bridge)
