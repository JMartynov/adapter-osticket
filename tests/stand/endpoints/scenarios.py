"""What every endpoint of the bridge must do, on the emulator and on every osTicket version.

One scenario for each operation of ``openapi.yaml`` and ``openapi-test.yaml``. ``see`` notes an
answer; the notes of a stand and of the emulator are compared afterwards. The checks that only a
real osTicket allows (SQL, mail, parallel requests) are in ``tests/stand/bridge``."""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any

from bridge_client import Answer, Bridge, Run, ago
from saf_adapter_sdk import reply_match_hash
from targets import FIELDS, Same

LOG = b"synthetic log\n"
#: Longer than a text column of osTicket: the database keeps 65,535 bytes of it, without an error.
LONG = "\u00e4" * 40_000
KEPT = 32_767
FILE = {"filename": "Gr\u00f6\u00dfe.txt", "mime": "text/plain"} | {
    "content_base64": base64.b64encode(LOG).decode()
}
NOBODY = 999_999_999


class Seen:
    """The notes of one scenario on one target."""

    def __init__(self, run: Run) -> None:
        self.run = run
        self.bridge: Bridge = run.bridge
        self.statuses: set[int] = set()
        self.notes: list[tuple[str, Any]] = []
        self._same = Same(run.id)

    def see(self, what: str, answer: Answer, status: int = 200) -> Any:
        assert answer.status == status, (what, answer.status, answer.body)
        self.statuses.add(status)
        body = answer.body if answer.body is not None else {"bytes": len(answer.content)}
        self.notes.append((what, self._same.of(body)))
        return answer.body

    def refused(self, what: str, answer: Answer, code: str) -> None:
        assert answer.body["error_code"] == code, (what, answer.status, answer.body)
        self.see(what, answer, answer.status)

    def fact(self, what: str, value: Any) -> None:
        self.notes.append((what, self._same.of(value)))

    def kinds(self, what: str, answer: Answer) -> set[str]:
        """The kinds of objects of a run. How many of each osTicket makes is its own business."""
        assert answer.status == 200, answer.body
        self.statuses.add(200)
        found = {o["type"] for o in answer.body["objects"]}
        self.fact(what, sorted(found))
        return found

    def can_compose(self) -> bool:
        """osTicket 1.16.6 needs PHP's module "intl" to join a letter and a separate accent."""
        return "intl_missing" not in self.bridge.get("/health").body["warnings"]

    def all_on(self) -> None:
        applied = {f"apply_{name}": True for name in FIELDS}
        self.bridge.setup(customer_replies=True, hold_field="on_hold", **applied)


Scenario = Callable[[Seen], None]
SCENARIOS: dict[str, Scenario] = {}


def scenario(operation: str) -> Callable[[Scenario], Scenario]:
    def register(function: Scenario) -> Scenario:
        SCENARIOS[operation] = function
        return function

    return register


# ------------------------------------------------------------------ the same for every address


class Refusals:
    """What is refused at every address: keys, method, unknown parameters and objects."""

    def __init__(self, seen: Seen, method: str, path: str) -> None:
        bridge = seen.bridge
        self.seen, self.method, self.path = seen, method, path
        #: The test endpoints tell a stranger nothing, not even that they exist.
        self.testing = path.startswith("/__test__")
        self.keys = {
            "reading": bridge.keys.reading,
            "action": bridge.keys.action,
            "test": bridge._test_key,
        }
        ticket = str(seen.run.ticket())
        self.address = path.replace("{id}", ticket).replace("{run_id}", seen.run.id)

    def ask(self, key: str, address: str = "", method: str = "", **query: str) -> Answer:
        how = method or self.method
        body: dict[str, Any] | None = {} if how == "POST" else None
        return self.seen.bridge.call(how, address or self.address, key, query=query, body=body)

    def _refused(self, what: str, answer: Answer, code: str) -> None:
        self.seen.refused(what, answer, "NOT_FOUND" if self.testing else code)

    def check_keys(self, allowed: set[str]) -> None:
        self._refused("no key", self.ask(""), "UNAUTHORIZED")
        self._refused("wrong key", self.ask("x" * 43), "UNAUTHORIZED")
        for name in sorted(set(self.keys) - allowed):
            code = "UNAUTHORIZED" if name == "test" else "KEY_NOT_ALLOWED"
            self._refused(f"{name} key", self.ask(self.keys[name]), code)

    def check_address(self, key: str) -> None:
        self._refused("other method", self.ask(key, method="PATCH"), "METHOD_NOT_ALLOWED")
        self.seen.refused("address below", self.ask(key, f"{self.address}/x"), "NOT_FOUND")
        if "{id}" in self.path and self.method == "GET":
            missing = self.ask(key, self.path.replace("{id}", str(NOBODY)))
            self.seen.refused("unknown object", missing, "NOT_FOUND")

    def check_content(self, key: str) -> None:
        if self.method == "GET" and not self.testing:
            answer = self.ask(key, typo="1")
            self.seen.refused("unknown parameter", answer, "VALIDATION_ERROR")
        if self.method == "POST":
            self.seen.all_on()  # the switches are asked before the content of a request
            plain = {"Content-Type": "text/plain"}
            answer = self.seen.bridge.call("POST", self.address, key, headers=plain)
            self.seen.refused("not JSON", answer, "INVALID_REQUEST")
            self.seen.bridge.setup()


def common(seen: Seen, method: str, path: str, keys: set[str]) -> None:
    """The refusals of one address of the contract; ``keys`` open it."""
    refusals = Refusals(seen, method, path)
    key = refusals.keys[max(keys)]
    refusals.check_keys(keys)
    refusals.check_address(key)
    refusals.check_content(key)


def hidden(seen: Seen) -> int:
    """A ticket that the bot's account may not see looks like a missing one."""
    return seen.run.ticket(department_id=seen.bridge.ids["hidden_department"])


# ------------------------------------------------------------------ reading


def _only_of_a_stand(health: Answer) -> None:
    """A warning about how a stand is installed: no list of proxies."""
    warnings = health.body["warnings"]
    health.body["warnings"] = sorted(w for w in warnings if w != "proxy_not_declared")


@scenario("getHealth")
def _health(seen: Seen) -> None:
    for key in (seen.bridge.keys.reading, seen.bridge.keys.action):
        answer = seen.bridge.get("/health", key)
        _only_of_a_stand(answer)
        body = seen.see("health", answer)
        assert body["osticket_version"] == seen.bridge.stand.version
    seen.all_on()
    answer = seen.bridge.get("/health")
    _only_of_a_stand(answer)
    body = seen.see("everything on", answer)
    assert set(body["capabilities"]["apply_fields"]) == set(FIELDS)
    assert body["capabilities"]["customer_replies"] is True


@scenario("listChanges")
def _changes(seen: Seen) -> None:
    run, get = seen.run, seen.bridge.get
    own = [run.ticket(subject=f"Ticket {n}") for n in range(3)]
    secret = hidden(seen)
    found, answer = [], get("/changes", limit=2)
    while answer.body["has_more"]:
        found += answer.body["items"]
        answer = get("/changes", cursor=answer.body["next_cursor"], limit=2)
    found += answer.body["items"]
    listed = [item["ticket_id"] for item in found]
    assert listed == sorted(listed)
    assert [n for n in listed if n >= own[0]] == own
    assert secret not in listed
    seen.fact("own", [item for item in found if item["ticket_id"] in own])
    cursor = answer.body["next_cursor"]
    run.answer(own[1], "one more message")
    again = [item["ticket_id"] for item in get("/changes", cursor=cursor).body["items"]]
    assert own[1] in again
    seen.see("nothing since tomorrow", get("/changes", since=ago(days=-1)))
    seen.refused(
        "cursor and since", get("/changes", cursor=cursor, since=ago(days=1)), "VALIDATION_ERROR"
    )
    for name, query in {
        "zero": {"limit": 0},
        "too many": {"limit": 101},
        "words": {"limit": "x"},
        "no time": {"since": "today"},
        "no cursor": {"cursor": "nonsense"},
    }.items():
        seen.refused(name, get("/changes", **query), "VALIDATION_ERROR")  # type: ignore[arg-type]


@scenario("findTicketByNumber")
def _by_number(seen: Seen) -> None:
    get = seen.bridge.get
    ticket = seen.run.ticket()
    number = seen.run.detail(ticket)["ticket"]["number"]
    body = seen.see("found", get("/tickets", number=number))
    assert [i["ticket_id"] for i in body["items"]] == [ticket]
    assert seen.see("none", get("/tickets", number="0"))["items"] == []
    seen.bridge.hide(ticket)
    assert seen.see("hidden", get("/tickets", number=number))["items"] == []
    seen.refused("no number", get("/tickets"), "VALIDATION_ERROR")
    seen.refused("too long", get("/tickets", number="1" * 21), "VALIDATION_ERROR")


@scenario("getTicket")
def _ticket(seen: Seen) -> None:
    run, get = seen.run, seen.bridge.get
    ticket = run.ticket(
        subject='Gr\u00f6\u00dfe <tag> & "Farbe" \U0001f600 falsch',
        customer={"email": run.email(), "name": "Test Customer", "organization": "Made up"},
        priority_id=3,
        topic_id=2,
        due_at="2026-12-31T12:00:00Z",
        fields={"product_version": "2026.1", "internal_remark": "Please refund it"},
        field_files={"upload": [FILE]},
        entries=[
            {
                "kind": "client",
                "body": "a <b>&amp;\n\tb",
                "created_at": ago(days=2),
                "files": [FILE],
            },
            {"kind": "staff", "body": "Which version?", "created_at": ago(days=2, seconds=-1)},
            {"kind": "client", "format": "html", "created_at": ago(days=2, seconds=-2)}
            | {"body": "<p>one</p><p>two &amp; 1 &lt; 2</p><script>x()</script>"},
            {"kind": "internal_note", "body": "Known", "created_at": ago(days=2, seconds=-3)},
        ],
    )
    body = seen.see("whole", get(f"/tickets/{ticket}"))
    assert [e["kind"] for e in body["entries"]] == ["client", "staff", "client", "internal_note"]
    assert "Test Customer" not in str(body) and run.id not in str(body)
    assert "refund" not in str(body) and "remark" not in str(body)
    assert body["ticket"]["fields_omitted"] == 1
    short = seen.see("short", get(f"/tickets/{ticket}", limit=1))
    assert (len(short["entries"]), short["older_entries_omitted"]) == (1, 3)
    seen.refused("hidden", get(f"/tickets/{hidden(seen)}"), "NOT_FOUND")
    first, second = run.ticket(), run.ticket()
    for child in (first, second):
        run.act(child, "link", other_ticket_id=ticket)
    seen.bridge.hide(second)
    related = seen.see("a related one is hidden", get(f"/tickets/{ticket}", limit=1))["ticket"]
    assert [r["ticket_id"] for r in related["related"]] == [first]
    waiting = run.ticket(fields={"on_hold": "1"})
    assert run.detail(waiting)["ticket"]["fields_omitted"] == 1
    assert run.detail(first)["ticket"]["fields_omitted"] == 0
    seen.bridge.setup(hold_field="on_hold")
    assert seen.see("not on hold", get(f"/tickets/{ticket}"))["ticket"]["is_on_hold"] is False
    on_hold = seen.see("on hold", get(f"/tickets/{waiting}"))["ticket"]
    assert (on_hold["is_on_hold"], on_hold["fields_omitted"]) == (True, 0)
    long = run.detail(run.ticket(subject=LONG, fields={"product_version": LONG}))["ticket"]
    seen.fact("long texts", [len(long["subject"]), len(long["custom_fields"]["product_version"])])
    assert (long["subject_truncated"], long["custom_fields_truncated"]) == (
        True,
        ["product_version"],
    )


@scenario("listEntries")
def _entries(seen: Seen) -> None:
    lines = [
        {"kind": "client", "body": f"message {n}", "created_at": ago(days=2, seconds=-n)}
        for n in range(5)
    ]
    ticket = seen.run.ticket(entries=lines)
    path = f"/tickets/{ticket}/entries"
    page = seen.see("newest", seen.bridge.get(path, limit=2))
    found = page["entries"]
    while page["has_more"]:
        older = seen.bridge.get(path, before=found[0]["entry_id"], limit=2)
        page = seen.see("older", older)
        found = page["entries"] + found
    assert [e["body"] for e in found] == [line["body"] for line in lines]
    seen.refused("hidden", seen.bridge.get(f"/tickets/{hidden(seen)}/entries"), "NOT_FOUND")
    seen.refused("zero", seen.bridge.get(path, before=0), "VALIDATION_ERROR")


@scenario("getVersion")
def _version(seen: Seen) -> None:
    ticket = seen.run.ticket()
    path = f"/tickets/{ticket}/version"
    first = seen.see("first", seen.bridge.get(path))["version_token"]
    assert seen.see("unchanged", seen.bridge.get(path))["version_token"] == first
    seen.run.answer(ticket, "one more message")
    assert seen.see("changed", seen.bridge.get(path))["version_token"] != first
    seen.refused("hidden", seen.bridge.get(f"/tickets/{hidden(seen)}/version"), "NOT_FOUND")


@scenario("listEvents")
def _events(seen: Seen) -> None:
    run, ticket = seen.run, seen.run.ticket()
    path = f"/tickets/{ticket}/events"
    before = {e["event_id"] for e in seen.bridge.get(path).body["events"]}
    seen.fact("a new ticket has events", bool(before))
    for action in ("assign", "close", "reopen"):
        run.act(ticket, action)
    body = seen.see("after staff worked", seen.bridge.get(path))
    names = [e["name"] for e in body["events"] if e["event_id"] not in before]
    assert names == ["assigned", "closed", "reopened"]
    first = body["events"][0]["event_id"]
    later = seen.see("page", seen.bridge.get(path, after=first, limit=1))
    assert later["events"] == body["events"][1:2]
    assert seen.see("none yet", seen.bridge.get(path, since=ago(days=-1)))["events"] == []
    seen.refused("hidden", seen.bridge.get(f"/tickets/{hidden(seen)}/events"), "NOT_FOUND")


@scenario("listNoteMarks")
def _marks(seen: Seen) -> None:
    run, ticket = seen.run, seen.run.ticket()
    path = f"/tickets/{ticket}/note-marks"
    assert seen.see("none", seen.bridge.get(path))["notes"] == []
    run.note(ticket, "quoted [ref:saf-shared-0009]", "saf-shared-0001")
    run.note(ticket, "second", "saf-shared-0002")
    body = seen.see("all", seen.bridge.get(path))
    marks = [n["correlation_id"] for n in body["notes"]]
    assert marks == ["saf-shared-0001", "saf-shared-0002"]
    one = seen.see("one", seen.bridge.get(path, correlation_id="saf-shared-0002"))
    assert one["notes"] == body["notes"][1:]
    assert not seen.see("quoted", seen.bridge.get(path, correlation_id="saf-shared-0009"))["notes"]
    seen.refused("short", seen.bridge.get(path, correlation_id="x"), "VALIDATION_ERROR")


@scenario("listHistory")
def _history(seen: Seen) -> None:
    run = seen.run

    def customer(name: str) -> dict[str, str]:
        return {"email": run.email(name), "name": "Test", "organization": "Made up"}

    now = run.ticket(customer=customer("a"))
    older = run.ticket(
        customer=customer("a"), subject="Older", created_at=ago(days=50), status_id=3
    )
    colleague = run.ticket(customer=customer("b"), subject="Colleague")
    run.ticket(customer=customer("c") | {"organization": "Another"}, subject="Stranger")
    run.ticket(customer=customer("a"), department_id=seen.bridge.ids["hidden_department"])
    path = f"/tickets/{now}/history"
    body = seen.see("both", seen.bridge.get(path))
    assert [i["ticket_id"] for i in body["items"]] == [older, colleague]
    assert seen.see("page", seen.bridge.get(path, limit=1))["has_more"] is True


@scenario("getAttachment")
def _attachment(seen: Seen) -> None:
    def file_of(ticket: int) -> int:
        return int(seen.run.detail(ticket)["entries"][0]["attachments"][0]["attachment_id"])

    entry = {"kind": "client", "body": "see file", "created_at": ago(days=2), "files": [FILE]}
    ticket = seen.run.ticket(entries=[entry])
    path = f"/attachments/{file_of(ticket)}"
    answer = seen.bridge.get(path)
    seen.see("bytes", answer)
    assert answer.content == LOG
    names = ("content-type", "content-disposition", "content-length")
    seen.fact("headers", {name: answer.headers.get(name) for name in names})
    seen.bridge.hide(ticket)
    seen.refused("of a hidden ticket", seen.bridge.get(path), "NOT_FOUND")


def _before(number: int) -> dict[str, Any]:
    """Lists start after an id; there is none before the first."""
    return {"after": number - 1} if number > 1 else {}


@scenario("listKnowledge")
def _knowledge(seen: Seen) -> None:
    def article(key: str, visibility: str) -> dict[str, str]:
        text = {"question": f"{key}?", "answer": "<p>a &amp; b</p><ul><li>c</li></ul>"}
        return text | {"key": key, "visibility": visibility, "updated_at": ago(days=3)}

    before = seen.bridge.get("/health").body["articles"]
    ids = seen.run.seed(knowledge=[article("open", "public"), article("inner", "internal")])
    counted = seen.bridge.get("/health").body["articles"]
    assert counted == {kind: count + 1 for kind, count in before.items()}
    assert set(counted) == {"public", "internal"}
    after = _before(ids["faq:open"])
    page = seen.see("first", seen.bridge.get("/knowledge", limit=1, **after))
    assert (page["has_more"], page["items"][0]["visibility"]) == (True, "public")
    both = seen.see("both", seen.bridge.get("/knowledge", **after))
    assert [i["visibility"] for i in both["items"]] == ["public", "internal"]
    assert not seen.see("newer", seen.bridge.get("/knowledge", since=ago(days=-1)))["items"]
    ids = seen.run.seed(knowledge=[article("long", "public") | {"answer": LONG}])
    (long,) = seen.bridge.get("/knowledge", **_before(ids["faq:long"])).body["items"]
    assert (len(long["answer"]), long["answer_truncated"]) == (KEPT, True)


@scenario("listTemplates")
def _templates(seen: Seen) -> None:
    template = {"key": "t", "title": "Ask", "body": "Hi %{recipient.name}<br>log &amp; more?"}
    ids = seen.run.seed(templates=[template | {"updated_at": ago(days=3)}])
    page = seen.see("own", seen.bridge.get("/templates", **_before(ids["canned:t"])))
    assert [i["body"] for i in page["items"]] == ["Hi %{recipient.name}\nlog & more?"]
    assert not seen.see("none", seen.bridge.get("/templates", after=ids["canned:t"]))["items"]
    long = {"key": "long", "title": "Long", "body": LONG, "updated_at": ago(days=3)}
    after = _before(seen.run.seed(templates=[long])["canned:long"])
    (item,) = seen.bridge.get("/templates", **after).body["items"]
    assert (len(item["body"]), item["body_truncated"]) == (KEPT, True)


@scenario("getDirectory")
def _directory(seen: Seen) -> None:
    answer = seen.bridge.get("/directory")
    assert answer.status == 200
    seen.statuses.add(200)
    body, ids = answer.body, seen.bridge.ids
    # Names and numbers of departments and people belong to the helpdesk; these do not.
    for name in ("statuses", "priorities"):
        seen.fact(name, [tuple(sorted(row.items())) for row in body[name]])
    seen.fact("parts", {name: sorted(rows[0]) for name, rows in body.items() if name != "ok"})
    access = {a["staff_id"]: a["department_ids"] for a in body["staff_access"]}
    assert ids["open_department"] in access[ids["bot"]]
    assert ids["hidden_department"] not in access[ids["bot"]]
    listed = [d["id"] for d in body["departments"]]
    seen.fact("the hidden department is listed", ids["hidden_department"] in listed)


# ------------------------------------------------------------------ writing


@scenario("addNote")
def _note(seen: Seen) -> None:
    run, ticket = seen.run, seen.run.ticket()
    version = run.version(ticket)
    text = '  Host <your-host> & "x"\n\n\n\n\t1 &lt; 2 </div>  \n'
    first = seen.see("new", run.note(ticket, text, "saf-shared-0001"), 201)
    again = seen.see("again", run.note(ticket, "other text", "saf-shared-0001"))
    assert (again["note_id"], again["already_existed"]) == (first["note_id"], True)
    seen.refused(
        "old version",
        run.note(ticket, "x", "saf-shared-0002", expected_version=version),
        "STALE_CONTEXT",
    )
    seen.see("no version", run.note(ticket, "x", "saf-shared-0003", expected_version=None), 201)
    changed = seen.see("signs", run.note(ticket, "\u00a9 \U0001f600 end", "saf-shared-0004"), 201)
    assert changed["text_changed"] is True
    seen.fact("read back", [e for e in run.detail(ticket)["entries"] if e["is_bot"]])
    path = f"/tickets/{ticket}/notes"
    good: dict[str, Any] = {
        "body": "x",
        "correlation_id": "saf-shared-0005",
        "expected_version": None,
    }
    wrongs: dict[str, dict[str, Any]] = {
        "empty": {"body": " \n "},
        "control character": {"body": "a\u0007b"},
        "short id": {"correlation_id": "x"},
        "unknown field": {"typo": 1},
        "title": {"title": "<b>"},
        "too long": {"body": "&" * 15_000},
    }
    for name, wrong in wrongs.items():
        seen.refused(name, seen.bridge.post(path, good | wrong), "VALIDATION_ERROR")
    archived = run.ticket(status_id=4)
    seen.refused("archived", run.note(archived, "x", "saf-shared-0006"), "ACTION_NOT_POSSIBLE")
    seen.refused("hidden", seen.bridge.post(f"/tickets/{hidden(seen)}/notes", good), "NOT_FOUND")


def _change(seen: Seen, ticket: int, changes: dict[str, int], **more: Any) -> Answer:
    now = seen.run.detail(ticket)["ticket"]
    body: dict[str, Any] = {
        "mode": "apply",
        "expected_version": now["version_token"],
        "correlation_id": "saf-shared-0001",
        "set": changes,
        "expected_from": {name: now[name] for name in changes},
        "not_after": ago(minutes=-10),
    }
    path = f"/tickets/{ticket}/metadata"
    return seen.bridge.post(path, body | more, seen.bridge.keys.action)


@scenario("changeMetadata")
def _metadata(seen: Seen) -> None:
    run, ids, ticket = seen.run, seen.bridge.ids, seen.run.ticket()
    old = run.version(ticket)
    dry = {"mode": "dry_run", "expected_version": old, "correlation_id": "saf-shared-0001"}
    path = f"/tickets/{ticket}/metadata"
    seen.see("dry run, off", seen.bridge.post(path, dry | {"set": {"status_id": 3}}))
    seen.refused("off", _change(seen, ticket, {"status_id": 3}), "FEATURE_DISABLED")
    seen.all_on()
    # A hold field that is new to the bridge is a new fact about the ticket.
    old = run.version(ticket)
    dry |= {"expected_version": old}
    planned = dry | {"set": {"staff_id": ids["agent"], "priority_id": 3}}
    names = seen.see("reading key", seen.bridge.post(path, planned))["staff_names"]
    assert not names
    answer = seen.bridge.post(path, planned, seen.bridge.keys.action)
    assert set(answer.body["staff_names"]) == {str(ids["agent"])}
    assert run.version(ticket) == old
    seen.refused(
        "one impossible",
        _change(seen, ticket, {"priority_id": 4, "department_id": NOBODY}),
        "ACTION_NOT_POSSIBLE",
    )
    assert run.version(ticket) == old
    changes = ("priority_id", 3), ("department_id", ids["open_department"])
    for name, value in (*changes, ("staff_id", ids["agent"]), ("status_id", 3), ("status_id", 1)):
        body = seen.see(
            f"{name} {value if name in ('priority_id', 'status_id') else ''}",
            _change(seen, ticket, {name: value}),
        )
        assert run.detail(ticket)["ticket"][name] == value
        assert body["new_version"] == run.version(ticket)
    events = seen.bridge.get(f"/tickets/{ticket}/events").body["events"]
    kept = ("name", "type", "field", "is_bot")
    seen.fact("events", [{k: e[k] for k in kept} for e in events if e["is_bot"]])
    seen.see("nothing to do", _change(seen, ticket, {"status_id": 1}))
    late = {"not_after": ago(minutes=1)}
    seen.refused("late", _change(seen, ticket, {"priority_id": 1}, **late), "ACTION_NOT_POSSIBLE")
    other = {"expected_from": {"priority_id": 4}}
    seen.refused("not as seen", _change(seen, ticket, {"priority_id": 1}, **other), "STALE_CONTEXT")
    version = {"expected_version": old}
    seen.refused("old", _change(seen, ticket, {"priority_id": 1}, **version), "STALE_CONTEXT")
    for name, wrong in {"archive": {"status_id": 4}, "no such status": {"status_id": 999}}.items():
        seen.refused(name, _change(seen, ticket, wrong), "ACTION_NOT_POSSIBLE")
    seen.refused("nothing named", _change(seen, ticket, {}), "VALIDATION_ERROR")
    overdue = run.ticket(staff_id=ids["agent"], due_at=ago(days=1))
    seen.bridge.mark_overdue(overdue)
    seen.see("close", _change(seen, overdue, {"status_id": 3}))
    closed = run.detail(overdue)["ticket"]
    seen.fact("closed", closed)
    assert (closed["staff_id"], closed["is_overdue"], closed["due_at"]) == (
        ids["agent"],
        False,
        None,
    )


TEXT = "Hello,\n\nplease check <your-host> & try \u201eagain\u201c."


def _context(seen: Seen, ticket: int, key: str | None = None, **body: Any) -> Answer:
    path = f"/tickets/{ticket}/reply-context"
    return seen.bridge.post(path, {"own_notes": []} | body, key or seen.bridge.keys.action)


def _approved(seen: Seen, ticket: int, **more: Any) -> dict[str, Any]:
    given = _context(seen, ticket).body
    return {
        "text": TEXT,
        "expected_version": given["version_token"],
        "expected_context": given["context_token"],
        "own_notes": [],
        "not_after": ago(minutes=-10),
        "test_only": True,
        "correlation_id": "saf-shared-0001",
        **{name: given[name] for name in ("recipient_id", "thread_id", "after_entry_id")},
        **more,
    }


def _send(seen: Seen, ticket: int, body: dict[str, Any]) -> Answer:
    return seen.bridge.post(f"/tickets/{ticket}/replies", body, seen.bridge.keys.action)


@scenario("getReplyContext")
def _reply_context(seen: Seen) -> None:
    run, ticket = seen.run, seen.run.ticket()
    seen.refused("off", _context(seen, ticket), "FEATURE_DISABLED")
    seen.all_on()
    prepared = seen.see("reading key", _context(seen, ticket, seen.bridge.keys.reading))
    assert set(prepared["display"].values()) == {""}
    shown = seen.see("action key", _context(seen, ticket))
    assert run.email() in shown["display"]["recipient"]
    note = run.note(ticket, "own note", "saf-shared-0001").body["note_id"]
    own = seen.see("own note", _context(seen, ticket, own_notes=[note]))
    assert own["context_token"] == shown["context_token"]
    assert seen.see("foreign", _context(seen, ticket))["context_token"] != shown["context_token"]
    for name, status in {"closed": 3, "archived": 4}.items():
        other = run.ticket(status_id=status)
        seen.refused(name, _context(seen, other), "REPLY_NOT_POSSIBLE")
    seen.refused("hidden", _context(seen, hidden(seen)), "NOT_FOUND")
    seen.refused("unknown field", _context(seen, ticket, typo=1), "VALIDATION_ERROR")


@scenario("sendReply")
def _reply(seen: Seen) -> None:
    run, ticket = seen.run, seen.run.ticket()
    seen.all_on()
    body = _approved(seen, ticket)
    seen.bridge.setup()
    seen.refused("off", _send(seen, ticket, body), "FEATURE_DISABLED")
    seen.all_on()
    sent = seen.see("sent", _send(seen, ticket, body), 201)
    again = seen.see("again", _send(seen, ticket, body))
    assert (again["entry_id"], again["already_existed"]) == (sent["entry_id"], True)
    last = run.detail(ticket)["entries"][-1]
    seen.fact("entry", last)
    assert (last["body"], last["kind"], last["is_bot"]) == (TEXT, "staff", True)
    wrongs = {"emoji": "Hi \U0001f600", "variable": "Hi %{signature}", "coded": "Hi %%7Bsignature}"}
    for name, text in wrongs.items():
        answer = _send(seen, ticket, _approved(seen, ticket, text=text))
        seen.refused(name, answer, "TEXT_NOT_STORABLE")
    unseen = _send(seen, hidden(seen), body | {"text": "Hi \U0001f600"})
    seen.refused("the text is checked before the ticket", unseen, "TEXT_NOT_STORABLE")
    _separate_accents(seen)
    late = _approved(seen, ticket, text="too late", not_after=ago(minutes=1))
    seen.refused("late", _send(seen, ticket, late), "REPLY_NOT_POSSIBLE")
    old = _approved(seen, ticket, text="second")
    run.answer(ticket, "solved")
    seen.refused("new message", _send(seen, ticket, old), "STALE_CONTEXT")
    stranger = _approved(seen, ticket, text="third", recipient_id=NOBODY)
    seen.refused("another recipient", _send(seen, ticket, stranger), "STALE_CONTEXT")
    _closed_meanwhile(seen)
    held = run.ticket(fields={"on_hold": "1"})
    seen.refused("on hold", _send(seen, held, _approved(seen, held)), "REPLY_NOT_POSSIBLE")
    seen.refused("unknown field", _send(seen, ticket, old | {"typo": 1}), "VALIDATION_ERROR")
    assert sum(e["is_bot"] for e in run.detail(ticket)["entries"]) == 1


def _closed_meanwhile(seen: Seen) -> None:
    """Closing changes the version too, but "changed" would send the approver back for nothing."""
    ticket = seen.run.ticket()
    approved = _approved(seen, ticket)
    seen.run.act(ticket, "close")
    answer = _send(seen, ticket, approved)
    seen.refused("closed after the approval", answer, "REPLY_NOT_POSSIBLE")
    assert answer.error[2] == ["ticket_closed"]
    assert not any(e["is_bot"] for e in seen.run.detail(ticket)["entries"])


def _separate_accents(seen: Seen) -> None:
    """Either osTicket joins them as the client does, or nothing is sent."""
    ticket = seen.run.ticket()
    for name, text in {
        "accent": "Gru\u0308\u00dfe",
        "sign": "10 k\u2126",
        "Hindi": "\u0928\u092e\u0938\u094d\u0924\u0947",
        "several": "e\u0301 e\u0301 \u2126 \U0001f600",
    }.items():
        body = _approved(seen, ticket, text=text)
        answer = _send(seen, ticket, body)
        if name == "several" or not seen.can_compose():
            seen.refused(name, answer, "TEXT_NOT_STORABLE")
            continue
        sent = seen.see(name, answer, 201)
        again = _send(seen, ticket, body)
        assert again.body["entry_id"] == sent["entry_id"]
    composed = _send(seen, ticket, _approved(seen, ticket, text="Gr\u00fc\u00dfe \u1f00"))
    seen.see("whole letters", composed, 201)


@scenario("findReply")
def _find_reply(seen: Seen) -> None:
    ticket = seen.run.ticket()
    path = f"/tickets/{ticket}/replies/lookup"
    names = ("thread_id", "after_entry_id")

    def ask(text: str = TEXT, **more: Any) -> Answer:
        body = {n: asked[n] for n in names} | {"match_hash": reply_match_hash(text)}
        return seen.bridge.post(path, body | more, seen.bridge.keys.action)

    seen.all_on()
    asked = _approved(seen, ticket)
    assert seen.see("not sent", ask())["reply"] is None
    sent = _send(seen, ticket, asked).body
    assert seen.see("sent", ask())["reply"]["entry_id"] == sent["entry_id"]
    assert seen.see("another text", ask("another text"))["reply"] is None
    assert seen.see("later", ask(after_entry_id=sent["entry_id"]))["reply"] is None
    seen.refused("no hash", ask(match_hash="x"), "VALIDATION_ERROR")
    seen.bridge.setup()
    seen.refused("off", ask(), "FEATURE_DISABLED")
