"""What the connector says about an entry nobody may have written by hand (#38)."""

from __future__ import annotations

from typing import Any

import pytest

from saf_adapter_osticket import mapper, wire

STAFF = {"kind": "staff", "author": {"type": "staff", "id": 7}}
NOBODY = {"kind": "staff", "author": {"type": "system", "id": None}}
CUSTOMER = {"kind": "client", "author": {"type": "user", "id": 31}}


def is_automatic(who: dict[str, Any], **fields: Any) -> bool | None:
    raw = {
        "entry_id": 1,
        "channel": "email",
        "body": "Text",
        "body_truncated": False,
        "created_at": "2026-12-23T09:10:44Z",
        "is_bot": False,
        "correlation_id": None,
        "is_auto_reply": False,
        "attachments": [],
    }
    return mapper.entry(wire.Entry.model_validate(raw | who | fields)).is_auto_reply


@pytest.mark.parametrize("kind", ["auto_reply", "bulk", "bounce", "other"])
def test_a_marked_mail_stays_a_message_of_the_customer(kind: str) -> None:
    assert is_automatic(CUSTOMER, is_auto_reply=True, auto_kind=kind) is True


@pytest.mark.parametrize("who", [STAFF, NOBODY])
def test_the_answer_of_a_filter_is_automatic(who: dict[str, Any]) -> None:
    assert is_automatic(who, auto_kind="canned_response") is True


@pytest.mark.parametrize("kind", ["unknown", "a_kind_of_a_newer_plugin"])
def test_an_unknown_kind_stays_unknown(kind: str) -> None:
    assert is_automatic(NOBODY, auto_kind=kind) is None


@pytest.mark.parametrize("who", [STAFF, CUSTOMER])
def test_nothing_shows_an_automatic_message(who: dict[str, Any]) -> None:
    assert is_automatic(who, auto_kind=None) is False


def test_an_older_plugin_does_not_name_the_kind() -> None:
    assert is_automatic(CUSTOMER) is False
    assert is_automatic(CUSTOMER, is_auto_reply=True) is True
    assert is_automatic(STAFF) is False
    assert is_automatic(NOBODY) is None
