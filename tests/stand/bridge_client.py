"""Talks to the real bridge on a stand and checks every answer against its OpenAPI files (T-08)."""

from __future__ import annotations

import json
import os
import re
import secrets
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import stand
import yaml
from jsonschema import Draft202012Validator
from panel import StaffPanel
from stand import Secret

SIBLING = Path(__file__).resolve().parents[3] / "osticket-ai-bridge" / "docs"
SETUP = "/var/www/html/include/plugins/ai-bridge/dev-only/stand_setup.php"
KEY_FIELDS = ("reading_key", "reading_key_next", "action_key", "action_key_next")
BASE = "/api/ai-bridge/v1"


def _load(name: str) -> dict[str, Any]:
    docs = Path(os.environ.get("SAF_BRIDGE_DOCS") or SIBLING)
    loaded: dict[str, Any] = yaml.safe_load((docs / name).read_text("utf-8"))
    return loaded


@dataclass
class Keys:
    reading: str = field(default_factory=lambda: Secret(secrets.token_hex(32)), repr=False)
    action: str = field(default_factory=lambda: Secret(secrets.token_hex(32)), repr=False)


@dataclass(frozen=True)
class Answer:
    status: int
    headers: httpx.Headers
    body: Any
    content: bytes = field(repr=False)

    @property
    def error(self) -> tuple[int, str, list[str]]:
        return self.status, self.body["error_code"], self.body["reasons"]


class Bridge:
    """One stand with the plugin installed. ``call`` fails if an answer breaks the contract."""

    def __init__(self, one: stand.Stand, test_key: str) -> None:
        self.stand = one
        self.keys = Keys()
        self._test_key = Secret(test_key)
        # One connection per call: Apache may close an idle one while it is reused.
        single = httpx.Limits(max_keepalive_connections=0)
        self._http = httpx.Client(base_url=one.web_url, timeout=60, limits=single)
        self._specs = {"product": _load("openapi.yaml"), "test": _load("openapi-test.yaml")}
        self.succeeded: Counter[str] = Counter()
        self.settings: dict[str, str | bool] = {
            "reading_key": self.keys.reading,
            "action_key": self.keys.action,
            "allowed_ips": one.host_address(),
            "require_https": False,
            "custom_fields": "product_version, region",
            "max_attachment_mb": "1",
        }
        self.ids: dict[str, int] = self.setup()

    def setup(self, **changes: str | bool) -> dict[str, int]:
        """Stores settings through osTicket's own form, as an administrator would."""
        result = self.try_setup(**changes)
        assert result["settings"]["saved"], result["settings"]["errors"]
        return {name: value for name, value in result.items() if name != "settings"}

    def try_setup(self, **changes: str | bool) -> dict[str, Any]:
        text = Secret(json.dumps({"settings": self.settings | changes}))
        script = 'exec php "$1" "$(cat)"'
        out = self.stand.exec("osticket", "sh", "-c", script, "sh", SETUP, stdin=text)
        result: dict[str, Any] = json.loads(out.splitlines()[-1])
        return result

    def hide(self, ticket_id: int) -> None:
        """Moves a ticket to a department that the bot may not see. The plugin has no way to."""
        department = self.ids["hidden_department"]
        self.stand.query(
            f"UPDATE ost_ticket SET dept_id = {department:d} WHERE ticket_id = {ticket_id:d}"  # noqa: S608
        )

    def mark_overdue(self, ticket_id: int) -> None:
        """What osTicket's scheduled task does when the due time has passed."""
        self.stand.query(f"UPDATE ost_ticket SET isoverdue = 1 WHERE ticket_id = {ticket_id:d}")  # noqa: S608

    # ------------------------------------------------------------------------------ calls

    def get(self, path: str, key: str | None = None, **query: str | int) -> Answer:
        return self.call("GET", path, key, query=query)

    def post(self, path: str, body: Mapping[str, Any], key: str | None = None) -> Answer:
        return self.call("POST", path, key, body=body)

    def test(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        answer = self.call(method, f"/__test__{path}", self._test_key, body=body)
        assert answer.status in (200, 201), answer.body
        return answer.body

    def call(
        self,
        method: str,
        path: str,
        key: str | None = None,
        *,
        query: Mapping[str, str | int] | None = None,
        body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Answer:
        sent = {"X-API-Key": self.keys.reading if key is None else key} | dict(headers or {})
        response = self._http.request(
            method, f"{BASE}{path}", params=query, json=body, headers=sent
        )
        self._http.cookies.clear()
        is_json = response.headers.get("content-type", "").startswith("application/json")
        answer = Answer(
            response.status_code,
            response.headers,
            response.json() if is_json else None,
            response.content,
        )
        operation = self._check(method, path, answer)
        if operation and answer.status < 300:
            mode = f" {body['mode']}" if body and "mode" in body else ""
            self.succeeded[f"{operation['operationId']}{mode}"] += 1
        return answer

    def contract(self) -> dict[str, str]:
        """Every endpoint of the contract by the name used in ``succeeded``."""
        names: dict[str, str] = {}
        for spec in self._specs.values():
            for path, item in spec["paths"].items():
                for method in {"get", "post", "delete"} & set(item):
                    names[item[method]["operationId"]] = f"{method.upper()} {path}"
        change = next(name for name, call in names.items() if call.endswith("/metadata"))
        call = names.pop(change)
        return names | {f"{change} {mode}": f"{call} ({mode})" for mode in ("dry_run", "apply")}

    def as_root(self, sql: str) -> None:
        """For what osTicket's own database user may not do; only a stand has this account."""
        client = 'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb -u root osticket -e "$1"'
        self.stand.exec("db", "sh", "-c", client, "sh", sql)

    # ------------------------------------------------------------------------------ mail

    def mail_count(self) -> int:
        return int(httpx.get(f"{self.stand.mail_url}/api/v1/messages", timeout=30).json()["total"])

    def mails(self, address: str) -> list[dict[str, Any]]:
        """What the mail catcher received for an address."""
        search = httpx.get(
            f"{self.stand.mail_url}/api/v1/search", params={"query": f"to:{address}"}, timeout=30
        )
        found: list[dict[str, Any]] = search.json()["messages"]
        return found

    def mail_text(self, mail_id: str) -> str:
        mail = httpx.get(f"{self.stand.mail_url}/api/v1/message/{mail_id}", timeout=30)
        return str(mail.json()["Text"])

    def _check(self, method: str, path: str, answer: Answer) -> dict[str, Any] | None:
        """Compares an answer with the contract and returns the endpoint's description."""
        assert answer.headers["cache-control"] == "no-store", path
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert answer.headers["x-request-id"]
        spec = self._specs["test" if path.startswith("/__test__") else "product"]
        operation = _operation(spec, method, path)
        if operation is None:
            schema: dict[str, Any] = {"$ref": "#/components/schemas/Error"}
        else:
            described = operation["responses"].get(str(answer.status))
            assert described, f"{method} {path}: status {answer.status} is not in the contract"
            if "$ref" in described:
                described = _resolve(spec, described["$ref"])
            if answer.body is None:
                assert "application/octet-stream" in described["content"]
                return operation
            schema = described["content"]["application/json"]["schema"]
        validator = Draft202012Validator({**spec, **schema})
        assert [error.message for error in validator.iter_errors(answer.body)] == [], answer.body
        return operation


def _operation(spec: dict[str, Any], method: str, path: str) -> dict[str, Any] | None:
    for template, item in spec["paths"].items():
        pattern = re.sub(r"\{[a-z_]+\}", r"[^/]+", template)
        if re.fullmatch(pattern, path):
            found: dict[str, Any] | None = item.get(method.lower())
            return found
    return None


def _resolve(spec: dict[str, Any], ref: str) -> dict[str, Any]:
    node: Any = spec
    for part in ref.removeprefix("#/").split("/"):
        node = node[part]
    found: dict[str, Any] = node
    return found


def ago(**delta: float) -> str:
    """A time in the past as the contract writes it."""
    return (datetime.now(UTC) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Run:
    """Creates tickets for one test and plays the customer and other staff."""

    def __init__(self, bridge: Bridge, run_id: str) -> None:
        self.bridge = bridge
        self.id = run_id

    def email(self, name: str = "customer") -> str:
        return f"{name}@{self.id}.example.test"

    def seed(self, **parts: Any) -> dict[str, int]:
        """Returns the ids by "type:key"."""
        made = self.bridge.test("POST", "/seed", {"run_id": self.id, **parts})
        return {f"{o['type']}:{o['key']}": o["id"] for o in made["objects"] if o["key"]}

    def ticket(self, message: str = "It does not work.", **changes: Any) -> int:
        ticket: dict[str, Any] = {
            "key": "one",
            "subject": "Cannot connect",
            "customer": {"email": self.email(), "name": "Test Customer"},
            "created_at": ago(days=2),
            "entries": [{"kind": "client", "body": message, "created_at": ago(days=2)}],
        }
        return self.seed(tickets=[ticket | changes])["ticket:one"]

    def answer(self, ticket_id: int, text: str, sender: str = "customer", **more: Any) -> int:
        body = {"run_id": self.id, "from": self.email(sender), "text": text, **more}
        entry = self.bridge.test("POST", f"/tickets/{ticket_id}/customer-message", body)
        return int(entry["entry_id"])

    def act(self, ticket_id: int, action: str, **more: Any) -> int | None:
        body = {"run_id": self.id, "action": action, "staff_id": self.bridge.ids["agent"], **more}
        entry: int | None = self.bridge.test("POST", f"/tickets/{ticket_id}/staff-action", body)[
            "entry_id"
        ]
        return entry

    def version(self, ticket_id: int) -> str:
        answer = self.bridge.get(f"/tickets/{ticket_id}/version")
        assert answer.status == 200, answer.body
        return str(answer.body["version_token"])

    def detail(self, ticket_id: int, **query: Any) -> dict[str, Any]:
        answer = self.bridge.get(f"/tickets/{ticket_id}", **query)
        assert answer.status == 200, answer.body
        found: dict[str, Any] = answer.body
        return found

    def note(self, ticket_id: int, body: str, correlation: str, **more: Any) -> Answer:
        sent = {"body": body, "correlation_id": correlation}
        if "expected_version" not in more:
            more["expected_version"] = self.version(ticket_id)
        return self.bridge.post(f"/tickets/{ticket_id}/notes", sent | more)


def edit_field(bridge: Bridge, ticket_id: int, name: str, value: str) -> None:
    """As a member of staff does it in the panel; only then osTicket updates its index."""
    fields = bridge.stand.query(
        "SELECT f.name, f.id FROM ost_form_field f JOIN ost_form o ON o.id=f.form_id"
        " WHERE o.type='T'"
    )
    field_id = next(int(row[1]) for row in fields if row[0] == name)
    env = bridge.stand.write_env()
    with StaffPanel(bridge.stand.web_url) as panel:
        panel.login(env["OST_ADMIN_USER"], Secret(env["OST_ADMIN_PASSWORD"]))
        panel.edit_text_field(ticket_id, field_id, value)
