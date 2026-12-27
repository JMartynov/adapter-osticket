"""Core issue #155: the lists of groups, statuses, priorities and categories have names."""

from __future__ import annotations

import asyncio

from emulated import wire


def test_every_list_has_names_and_fits_the_ticket() -> None:
    w = wire()
    found = asyncio.run(w.adapter.list_directory_and_acl())
    ticket = asyncio.run(w.adapter.get_ticket_bundle(w.add("names")))
    lists = (found.groups, found.statuses, found.priorities)
    refs = (ticket.group_ref, ticket.status_ref, ticket.priority_ref)
    for items, ref in zip(lists, refs, strict=True):
        assert [i.name for i in items if i.ref == ref and i.name != ref]
    assert all(c.name for c in found.categories)
