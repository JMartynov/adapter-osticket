"""Who may call the bridge, from where and with which key."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator

import pytest
from bridge_client import Bridge, Run, ago
from panel import StaffPanel
from stand import Secret

pytestmark = pytest.mark.osticket_docker
CONFIG = "/var/www/html/include/ost-config.php"


@pytest.fixture
def proxies(bridge: Bridge) -> Iterator[Bridge]:
    """The gateway of the stand is declared as osTicket's trusted proxy."""
    declare_proxies(bridge, bridge.stand.host_address())
    yield bridge
    declare_proxies(bridge, "")
    bridge.setup()


def declare_proxies(bridge: Bridge, value: str) -> None:
    code = (
        '$c = file_get_contents($argv[1]); $n = preg_replace("/(.TRUSTED_PROXIES.,\\s*).*?\\)/",'
        " \"\\${1}'$argv[2]')\", $c, 1, $k); $k === 1 || exit(3);"
        " chmod($argv[1], 0644); file_put_contents($argv[1], $n);"
    )
    bridge.stand.exec("osticket", "php", "-r", code, CONFIG, value)
    # PHP looks only every 2 seconds whether a file has changed (opcache.revalidate_freq).
    time.sleep(2.5)


def caller_behind_the_gateway(bridge: Bridge) -> str:
    """This computer's address as the gateway sees it."""
    boxes = bridge.stand.containers()["gateway"]["NetworkSettings"]["Networks"]
    ports = next(net for name, net in boxes.items() if name.endswith("_ports"))
    return str(ports["Gateway"])


def test_health_tells_what_is_possible(bridge: Bridge) -> None:
    health = bridge.get("/health").body
    assert health["osticket_version"] == bridge.stand.version
    assert (health["key"], health["contract"]) == ("reading", "1.2")
    assert health["bot_staff_id"] == bridge.ids["bot"]
    can = health["capabilities"]
    assert (can["notes"], can["customer_replies"], can["apply_fields"]) == (True, False, [])
    assert can["max_attachment_bytes"] == 1048576
    is_new = bridge.stand.version in ("1.18.5", "1.17.9")
    assert (["U+00B0", "U+00B0"] in can["unstorable_characters"]) == is_new
    # The stands have no PHP module "intl"; osTicket brings a replacement since 1.17.
    expected = {"proxy_not_declared"} | (
        {"intl_missing"} if bridge.stand.version == "1.16.6" else set()
    )
    expected |= set() if is_new else {"osticket_version_outdated"}
    assert set(health["warnings"]) == expected
    assert bridge.get("/health", bridge.keys.action).body["key"] == "action"


def test_a_missing_or_wrong_key_learns_nothing(bridge: Bridge) -> None:
    for key in ("", "x", bridge.keys.reading[:-1], bridge.keys.reading.upper() + "A"):
        for path in ("/health", "/tickets/1", "/no-such-address"):
            assert bridge.get(path, key).error == (401, "UNAUTHORIZED", [])


def test_the_key_from_the_authorization_header_is_ignored(bridge: Bridge) -> None:
    headers = {"Authorization": f"Bearer {bridge.keys.reading}"}
    assert bridge.call("GET", "/health", "", headers=headers).status == 401


def test_each_key_opens_only_its_own_endpoints(bridge: Bridge) -> None:
    for path in ("/changes", "/tickets/1", "/knowledge", "/templates", "/directory"):
        assert bridge.get(path, bridge.keys.action).error[:2] == (403, "KEY_NOT_ALLOWED")
    assert bridge.post("/tickets/1/notes", {}, bridge.keys.action).error[1] == "KEY_NOT_ALLOWED"
    for path in ("/tickets/1/replies", "/tickets/1/replies/lookup"):
        assert bridge.post(path, {}, bridge.keys.reading).error[1] == "KEY_NOT_ALLOWED"


def test_wrong_method_and_unknown_address(bridge: Bridge) -> None:
    assert bridge.post("/changes", {}).error[:2] == (405, "METHOD_NOT_ALLOWED")
    assert bridge.get("/tickets/1/notes").error[1] == "METHOD_NOT_ALLOWED"
    for method in ("PUT", "DELETE", "PATCH"):
        assert bridge.call(method, "/tickets/1").error[1] == "METHOD_NOT_ALLOWED"
    for path in ("/", "/nothing", "/tickets/0", "/tickets/abc", "/tickets/1/", "/tickets/1/x"):
        assert bridge.get(path).error[:2] == (404, "NOT_FOUND")


def test_the_method_cannot_be_replaced(bridge: Bridge) -> None:
    answer = bridge.call("POST", "/tickets/1", query={"_method": "GET"}, body={})
    assert answer.error[1] == "INVALID_REQUEST"
    assert bridge.get("/tickets/1/notes", _method="POST").error[1] == "INVALID_REQUEST"


def test_unknown_or_wrong_values_are_refused(bridge: Bridge) -> None:
    for query in ({"limit": 0}, {"limit": 101}, {"limit": "x"}, {"typo": 1}, {"since": "today"}):
        assert bridge.get("/changes", **query).error[:2] == (422, "VALIDATION_ERROR")
    plain = {"Content-Type": "text/plain"}
    assert bridge.call("POST", "/tickets/1/notes", headers=plain).error[1] == "INVALID_REQUEST"


def test_test_endpoints_and_product_have_separate_keys(bridge: Bridge) -> None:
    for key in (bridge.keys.reading, bridge.keys.action, ""):
        assert bridge.get("/__test__/health", key).error == (404, "NOT_FOUND", [])
    assert bridge.test("GET", "/health")["test_mode"] is True
    assert bridge.get("/health", bridge._test_key).status == 401


def test_test_endpoints_refuse_a_public_caller(bridge: Bridge) -> None:
    headers = {"X-Forwarded-For": "192.0.2.10"}
    assert bridge.call("GET", "/__test__/health", bridge._test_key, headers=headers).status == 404


def test_only_listed_addresses_and_https(bridge: Bridge) -> None:
    try:
        for listed in ("", "192.0.2.1", "192.0.2.0/24"):
            bridge.setup(allowed_ips=listed)
            # Without a declared proxy the header is only a claim.
            for headers in ({}, {"X-Forwarded-For": "192.0.2.1"}):
                assert bridge.call("GET", "/health", headers=headers).error[1] == "FORBIDDEN_IP"
        bridge.setup(require_https=True)
        for headers in ({}, {"X-Forwarded-Proto": "https"}):
            assert bridge.call("GET", "/health", headers=headers).error[1] == "HTTPS_REQUIRED"
    finally:
        bridge.setup()


def test_behind_a_declared_proxy(proxies: Bridge) -> None:
    caller = caller_behind_the_gateway(proxies)
    proxies.setup(allowed_ips=caller, require_https=True)
    https = {"X-Forwarded-Proto": "https"}
    answer = proxies.call("GET", "/health", headers=https)
    assert answer.status == 200
    assert "proxy_not_declared" not in answer.body["warnings"]
    assert proxies.get("/health").error[1] == "HTTPS_REQUIRED"
    proxies.setup(allowed_ips="192.0.2.1", require_https=False)
    forged = {"X-Forwarded-For": "192.0.2.1"}
    assert proxies.call("GET", "/health", headers=forged).error[1] == "FORBIDDEN_IP"


def test_a_proxy_list_that_trusts_everybody_closes_the_bridge(proxies: Bridge) -> None:
    declare_proxies(proxies, "*")
    proxies.setup(allowed_ips="*")
    assert proxies.get("/health").error[1] == "FORBIDDEN_IP"


def test_settings_store_only_hashes_and_refuse_bad_keys(bridge: Bridge) -> None:
    stored = bridge.try_setup()["settings"]["stored"]
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", stored["reading_key"])
    assert bridge.keys.reading not in str(stored)
    for changes in (
        {"reading_key": "short"},
        {"reading_key": "a" * 64},
        {"action_key": bridge.keys.reading},
        {"reading_key_next": "sha256:" + "0" * 64},
        {"allowed_ips": "192.0.2.1, nonsense"},
        {"max_attachment_mb": "101"},
        {"bot_staff_id": "nobody"},
    ):
        result = bridge.try_setup(**changes)["settings"]
        assert not result["saved"], changes
        assert result["stored"] == stored
    # What the page shows is the hash; saving it again changes nothing.
    again = bridge.try_setup(reading_key=stored["reading_key"], action_key=stored["action_key"])
    assert again["settings"]["stored"] == stored
    assert bridge.get("/health").status == 200


def test_keys_can_be_changed_without_a_gap(bridge: Bridge) -> None:
    successor = "0123456789abcdef" * 4
    try:
        bridge.setup(reading_key_next=successor)
        assert bridge.get("/health").status == bridge.get("/health", successor).status == 200
        bridge.setup(reading_key=successor)
        assert bridge.get("/health").status == 401
        bridge.setup(reading_key="")
        assert bridge.get("/health").status == bridge.get("/health", "").status == 401
    finally:
        bridge.setup()


def test_without_a_bot_account_nothing_can_be_read(bridge: Bridge) -> None:
    try:
        bridge.setup(bot_staff_id="")
        health = bridge.get("/health").body
        assert (health["bot_staff_id"], health["capabilities"]["notes"]) == (None, False)
        assert bridge.get("/changes").error[:2] == (403, "FEATURE_DISABLED")
    finally:
        bridge.setup()


def test_a_ticket_the_bot_may_not_see_does_not_exist(bridge: Bridge, run: Run) -> None:
    file = {"filename": "log.txt", "mime": "text/plain", "content_base64": "bG9n"}
    entries = [{"kind": "client", "body": "x", "created_at": ago(days=1), "files": [file]}]
    ticket_id = run.ticket(department_id=bridge.ids["hidden_department"], entries=entries)
    for rest in ("", "/entries", "/version", "/events", "/note-marks", "/history"):
        assert bridge.get(f"/tickets/{ticket_id}{rest}").error == (404, "NOT_FOUND", [])
    note = {"body": "x", "correlation_id": "AIB1-hidden", "expected_version": None}
    assert bridge.post(f"/tickets/{ticket_id}/notes", note).error[1] == "NOT_FOUND"
    assert ticket_id not in [item["ticket_id"] for item in bridge.get("/changes").body["items"]]
    objects = bridge.test("GET", f"/runs/{run.id}")["objects"]
    attachment = next(o["id"] for o in objects if o["type"] == "attachment")
    assert bridge.get(f"/attachments/{attachment}").error[1] == "NOT_FOUND"
    number = bridge.stand.query(f"SELECT number FROM ost_ticket WHERE ticket_id = {ticket_id:d}")  # noqa: S608
    assert bridge.get("/tickets", number=number[0][0]).body["items"] == []


def test_the_settings_page_has_one_value_for_each_box(bridge: Bridge) -> None:
    """Boxes with the same value would all be ticked together, customer replies among them."""
    env = bridge.stand.write_env()
    with StaffPanel(bridge.stand.web_url) as panel:
        panel.login(env["OST_ADMIN_USER"], Secret(env["OST_ADMIN_PASSWORD"]))
        path = "/scp/plugins.php?id=" + _first(r"plugins\.php\?id=(\d+)", panel, "/scp/plugins.php")
        if bridge.stand.version != "1.16.6":
            path += "&xid=" + _first(r"xid=(\d+)", panel, path)
        page = panel.page(path)
    boxes = re.findall(r'name="_field-checkboxes\[\]"[^>]*?value="\s*([^"]*)"', page)
    assert len(boxes) == len(set(boxes)) == 7, boxes
    assert "customer_replies" in boxes
    assert bridge.keys.reading not in page


def _first(pattern: str, panel: StaffPanel, path: str) -> str:
    found = re.search(pattern, panel.page(path))
    assert found, pattern
    return found.group(1)
