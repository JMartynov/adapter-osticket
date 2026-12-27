"""The scenarios of the addresses that exist only in test mode (``openapi-test.yaml``)."""

from __future__ import annotations

from typing import Any

from bridge_client import Answer, ago
from scenarios import FILE, Seen, scenario


def _test(seen: Seen, method: str, path: str, body: dict[str, Any] | None = None) -> Answer:
    return seen.bridge.call(method, f"/__test__{path}", seen.bridge._test_key, body=body)


@scenario("testHealth")
def _test_health(seen: Seen) -> None:
    assert seen.see("test mode", _test(seen, "GET", "/health"))["test_mode"] is True


@scenario("seed")
def _seed(seen: Seen) -> None:
    ticket: dict[str, Any] = {
        "key": "one",
        "subject": "Seeded",
        "customer": {"email": seen.run.email(), "name": "Test Customer"},
        "created_at": ago(days=2),
        "entries": [{"kind": "client", "body": "Text", "created_at": ago(days=2)}],
    }
    answer = _test(seen, "POST", "/seed", {"run_id": seen.run.id, "tickets": [ticket]})
    body = seen.kinds("seeded", answer)
    assert "ticket" in body
    foreign = ticket | {"customer": {"email": "a@otherrun.example.test", "name": "A"}}
    wrongs: dict[str, dict[str, Any]] = {
        "another run's address": {"run_id": seen.run.id, "tickets": [foreign]},
        "bad run id": {"run_id": "X", "tickets": []},
    }
    for name, wrong in wrongs.items():
        seen.refused(name, _test(seen, "POST", "/seed", wrong), "VALIDATION_ERROR")
    _seed_without_subject(seen, ticket)


def _seed_without_subject(seen: Seen, ticket: dict[str, Any]) -> None:
    """A mail may come without one; every other way in needs a subject that osTicket keeps."""

    def seed(subject: str, source: str) -> Answer:
        one = {"run_id": seen.run.id, "tickets": [ticket | {"subject": subject, "source": source}]}
        return _test(seen, "POST", "/seed", one)

    for subject in ("", "0"):
        assert "ticket" in seen.kinds(f"mail with subject {subject!r}", seed(subject, "email"))
    for subject, source in (("", "web"), ("0", "web"), ("<b></b>", "web"), ("<b></b>", "email")):
        seen.refused(f"{source}: {subject!r}", seed(subject, source), "VALIDATION_ERROR")
    made = _test(seen, "GET", f"/runs/{seen.run.id}").body["objects"]
    tickets = [seen.run.detail(o["id"])["ticket"] for o in made if o["type"] == "ticket"]
    seen.fact("subjects", sorted(ticket["subject"] for ticket in tickets))
    assert sum(ticket["subject"] == "[No Subject]" for ticket in tickets) == 2


@scenario("customerMessage")
def _customer_message(seen: Seen) -> None:
    run, ticket = seen.run, seen.run.ticket()
    run.act(ticket, "close")
    path = f"/tickets/{ticket}/customer-message"
    body = {"run_id": run.id, "from": run.email(), "text": "It is <b>back</b>", "files": [FILE]}
    seen.see("message", _test(seen, "POST", path, body))
    after = run.detail(ticket)
    seen.fact("entry", after["entries"][-1])
    assert after["ticket"]["state"] == "open"
    wrong = body | {"run_id": "otherrun1", "from": "a@otherrun1.example.test"}
    seen.refused("another run", _test(seen, "POST", path, wrong), "NOT_FOUND")
    seen.see("automatic", _test(seen, "POST", path, body | {"auto_reply": True}))
    last = run.detail(ticket)["entries"][-1]
    assert (last["is_auto_reply"], last["auto_kind"]) == (True, "auto_reply")
    for kind in ("auto_reply", "bulk", "bounce", "other"):
        seen.see(kind, _test(seen, "POST", path, body | {"auto_kind": kind}))
        last = run.detail(ticket)["entries"][-1]
        seen.fact(f"{kind} entry", last)
        assert (last["kind"], last["is_auto_reply"], last["auto_kind"]) == ("client", True, kind)


@scenario("staffAction")
def _staff_action(seen: Seen) -> None:
    run, ids = seen.run, seen.bridge.ids
    ticket, other, third = (run.ticket(subject=s) for s in ("One", "Two", "Three"))
    path = f"/tickets/{ticket}/staff-action"
    for action in ("lock", "unlock", "assign", "close", "reopen", "reply"):
        body = {"run_id": run.id, "action": action, "staff_id": ids["agent"]}
        body |= {"text": "Hello"} if action == "reply" else {}
        seen.see(action, _test(seen, "POST", path, body))
        now = run.detail(ticket)["ticket"]
        seen.fact(f"after {action}", {n: now[n] for n in ("state", "locked_by_other_staff")})
        seen.fact("assigned", now["staff_id"] == ids["agent"])
    template = {"key": "t", "title": "Hours", "body": "We open at nine.", "updated_at": ago(days=3)}
    canned = run.seed(templates=[template])["canned:t"]
    run.act(ticket, "canned_reply", template_id=canned)
    last = run.detail(ticket)["entries"][-1]
    seen.fact("answer of a filter", last)
    assert (last["is_auto_reply"], last["auto_kind"]) == (False, "canned_response")
    for action in ("link", "merge_into"):
        target = other if action == "link" else third
        run.act(ticket, action, other_ticket_id=target)
        for number in (ticket, target):
            now = run.detail(number)["ticket"]
            seen.fact(action, {n: now[n] for n in ("state", "related", "related_omitted")})
    worked = run.ticket()
    first = run.act(worked, "reply", text="first text")
    second = run.act(worked, "edit_entry", entry_id=first, text="second text")
    run.act(worked, "add_collaborator", email=run.email("second"))
    after = run.detail(worked)
    assert after["entries"][-1]["entry_id"] == second != first
    seen.fact("edited", after["entries"][-1])
    seen.fact("collaborators", after["ticket"]["collaborator_count"])
    body = {"run_id": run.id, "action": "dance", "staff_id": ids["agent"]}
    foreign = body | {"action": "edit_entry", "entry_id": second, "text": "x"}
    seen.refused("entry of another ticket", _test(seen, "POST", path, foreign), "NOT_FOUND")
    stranger = body | {"action": "add_collaborator", "email": "a@otherrun1.example.test"}
    seen.refused("another run's address", _test(seen, "POST", path, stranger), "VALIDATION_ERROR")
    seen.refused("unknown action", _test(seen, "POST", path, body), "VALIDATION_ERROR")
    seen.see("delete", _test(seen, "POST", path, body | {"action": "delete"}))
    seen.refused("deleted", seen.bridge.get(f"/tickets/{ticket}"), "NOT_FOUND")


@scenario("storedEntry")
def _stored(seen: Seen) -> None:
    ticket = seen.run.ticket()
    note = seen.run.note(ticket, "a <b> & c", "saf-shared-0001").body["note_id"]
    body = seen.bridge.test("GET", f"/entries/{note}/stored")
    seen.statuses.add(200)
    assert "a &lt;b&gt; &amp; c" in body["shown_value"]
    # The box around the text is osTicket's own and not part of the contract.
    seen.fact("stored", {n: body[n] for n in ("entry_id", "format", "shown_as", "value")})


@scenario("listRun")
def _list_run(seen: Seen) -> None:
    seen.run.ticket()
    path = f"/runs/{seen.run.id}"
    assert "ticket" in seen.kinds("one ticket", _test(seen, "GET", path))
    assert seen.see("unknown run", _test(seen, "GET", "/runs/nosuchrun1"))["objects"] == []


@scenario("cleanRun")
def _clean_run(seen: Seen) -> None:
    ticket = seen.run.ticket()
    path = f"/runs/{seen.run.id}"
    body = _test(seen, "DELETE", path).body
    assert (body["left"], body["removed"] > 0) == ([], True)
    assert _test(seen, "GET", path).body["objects"] == []
    seen.refused("the ticket is gone", seen.bridge.get(f"/tickets/{ticket}"), "NOT_FOUND")
    seen.see("nothing left to do", _test(seen, "DELETE", path))
