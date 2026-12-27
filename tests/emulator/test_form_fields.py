"""Core issue #141: only the fields that the settings name count as the customer's text."""

from __future__ import annotations

import asyncio

import pytest
from emulated import wire
from pydantic import ValidationError

from saf_adapter_osticket.config import OsTicketSettings

FIELDS = {"order_number": "TEST-10517", "remark": "for staff", "product": ""}
LABELS = {"order_number": "Order number", "product": "Product"}


def test_the_ticket_and_the_reply_have_the_named_fields() -> None:
    w = wire(replies=True, customer_fields=LABELS)
    ticket = w.add("form", fields=FIELDS)
    bundle = asyncio.run(w.adapter.get_ticket_bundle(ticket))
    assert bundle.custom_fields["remark"] == "for staff"  # the rules read it
    assert bundle.customer_fields() == [("Order number", "TEST-10517")]
    context = asyncio.run(w.adapter.get_reply_context(ticket))
    assert [f for f in context.customer_fields if f[1]] == [("Order number", "TEST-10517")]


def test_nothing_is_the_customers_text_by_default() -> None:
    w = wire()
    bundle = asyncio.run(w.adapter.get_ticket_bundle(w.add("form", fields=FIELDS)))
    assert bundle.customer_fields() == [] and bundle.custom_fields


@pytest.mark.parametrize("label", ["", "a: b", "a\nb", "<b>"])
def test_a_label_is_plain(label: str) -> None:
    with pytest.raises(ValidationError):
        OsTicketSettings.model_validate({"customer_fields": {"product": label}})
