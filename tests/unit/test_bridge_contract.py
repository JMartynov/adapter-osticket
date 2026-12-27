"""The bridge's contract documents agree with each other: OpenAPI files, api-contract.md, rules.

They live in osticket-ai-bridge, which may not contain Python (licensing boundary). The test reads
the checkout next to this one, or the folder in ``SAF_BRIDGE_DOCS``, and is skipped without it. With
``SAF_REQUIRE_BRIDGE_DOCS=1`` missing documents are a failure.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

import pytest
import yaml
from emulated import BRIDGE_DOCS as DOCS
from emulated import need_bridge_docs
from jsonschema import Draft202012Validator
from openapi_spec_validator import OpenAPIV31SpecValidator

need_bridge_docs()
TEXT = (DOCS / "api-contract.md").read_text("utf-8")
PRODUCT, TEST = (
    yaml.safe_load((DOCS / name).read_text("utf-8"))
    for name in ("openapi.yaml", "openapi-test.yaml")
)
EXAMPLES = {
    name: json.loads(block)
    for name, block in re.findall(r"Example `(\w+)`:\n\n```json\n(.*?)\n```", TEXT, re.S)
}
METHODS = ("get", "post", "delete", "put", "patch")


def operations(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        f"{method.upper()} {path}": item[method]
        for path, item in spec["paths"].items()
        for method in METHODS
        if method in item
    }


def errors(name: str, value: object, spec: dict[str, Any] = PRODUCT) -> list[str]:
    schema = {**spec, "$ref": f"#/components/schemas/{name}"}
    return [error.message for error in Draft202012Validator(schema).iter_errors(value)]


def headings() -> set[str]:
    found = re.findall(r"^#{3,4} `(GET|POST) (/[^`?]*)", TEXT, re.M)
    return {f"{method} {path}" for method, path in found}


@pytest.mark.parametrize("spec", [PRODUCT, TEST], ids=["product", "test"])
def test_openapi_is_valid(spec: dict[str, Any]) -> None:
    assert [e.message for e in OpenAPIV31SpecValidator(spec).iter_errors()] == []


def test_every_body_has_an_example_and_both_documents_show_the_same() -> None:
    used = set()
    for operation in operations(PRODUCT).values():
        bodies = [operation.get("requestBody", {}), *operation["responses"].values()]
        for body in bodies:
            schema = body.get("content", {}).get("application/json", {}).get("schema", {})
            used |= {schema["$ref"].rsplit("/", 1)[1]} if schema else set()
    assert used | {"Error"} == set(EXAMPLES)
    schemas = PRODUCT["components"]["schemas"]
    assert {name: schemas[name]["examples"] for name in EXAMPLES} == {
        name: [value] for name, value in EXAMPLES.items()
    }


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_example_matches_its_schema(name: str) -> None:
    assert errors(name, EXAMPLES[name]) == []


def test_every_endpoint_is_described_and_justified() -> None:
    found = operations(PRODUCT)
    assert headings() == set(found)
    assert [name for name, op in found.items() if not op["x-workflow-steps"]] == []


def test_test_endpoints_are_separate_and_listed() -> None:
    assert not [path for path in PRODUCT["paths"] if "__test__" in path]
    assert all(path.startswith("/__test__/") for path in TEST["paths"])
    listed = set(re.findall(r"^\| `((?:GET|POST|DELETE) /__test__/[^`]*)`", TEXT, re.M))
    assert listed == set(operations(TEST))


def test_product_has_no_destructive_method() -> None:
    assert {name.split()[0] for name in operations(PRODUCT)} == {"GET", "POST"}


def test_keys_follow_least_privilege() -> None:
    keys = {
        name: {key for option in op["security"] for key in option}
        for name, op in operations(PRODUCT).items()
    }
    both = {"GET /health", "POST /tickets/{id}/metadata"}
    # A reply is prepared where only the reading key is; sending and looking it up need the other.
    both.add("POST /tickets/{id}/reply-context")
    replies = {"POST /tickets/{id}/replies", "POST /tickets/{id}/replies/lookup"}
    assert replies <= set(keys)
    for name, allowed in keys.items():
        if name in both:
            assert allowed == {"readingKey", "actionKey"}
        else:
            assert allowed == ({"actionKey"} if name in replies else {"readingKey"}), name


def test_error_codes_and_statuses_agree() -> None:
    table = dict(re.findall(r"^\| `([A-Z_]+)` \| (\d{3}) ", TEXT, re.M))
    assert set(
        PRODUCT["components"]["schemas"]["Error"]["properties"]["error_code"]["enum"]
    ) == set(table)
    by_status: dict[str, set[str]] = {}
    for code, status in table.items():
        by_status.setdefault(status, set()).add(code)
    for name, operation in operations(PRODUCT).items():
        for status, answer in operation["responses"].items():
            if "$ref" in answer:
                shared = PRODUCT["components"]["responses"][answer["$ref"].rsplit("/", 1)[1]]
                named = set(re.findall(r"[A-Z]{3,}(?:_[A-Z]+)*", shared["description"]))
                assert named == by_status[status], f"{name} {status}"


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("NoteRequest", {"body": ""}),
        ("NoteRequest", {"correlation_id": "x' OR '1'='1"}),
        ("NoteRequest", {"staff_id": 1}),
        ("NoteRequest", {"expected_version": ""}),
        ("MetadataRequest", {"set": {}}),
        ("MetadataRequest", {"set": {"ticket_id": 5}}),
        ("MetadataRequest", {"mode": "delete"}),
        ("ReplyRequest", {"not_after": "2026-12-23 09:30"}),
        ("ReplyRequest", {"cc": ["someone@example.test"]}),
        ("ReplyLookupRequest", {"match_hash": "abc"}),
    ],
)
def test_wrong_requests_are_refused(name: str, change: dict[str, Any]) -> None:
    assert errors(name, {**EXAMPLES[name], **change}) != []


def test_applying_needs_the_old_values_and_the_end_of_the_approval() -> None:
    for field in ("expected_from", "not_after"):
        request = copy.deepcopy(EXAMPLES["MetadataRequest"])
        del request[field]
        assert errors("MetadataRequest", request) != []
        assert errors("MetadataRequest", {**request, "mode": "dry_run"}) == []


def test_a_note_must_name_the_version_or_say_that_it_does_not() -> None:
    request = dict(EXAMPLES["NoteRequest"])
    assert errors("NoteRequest", {**request, "expected_version": None}) == []
    del request["expected_version"]
    assert errors("NoteRequest", request) != []


def test_field_names_are_translated_completely() -> None:
    rows = re.findall(r"^\| `(\w+)` \| `(\w+_id)` \| `(\w+_ref)` \|$", TEXT, re.M)
    settings, fields, interface = (set(column) for column in zip(*rows, strict=True))
    schemas = PRODUCT["components"]["schemas"]
    capabilities = schemas["Health"]["properties"]["capabilities"]["properties"]
    assert settings == set(capabilities["apply_fields"]["items"]["enum"])
    assert fields == set(schemas["MetadataRequest"]["properties"]["set"]["properties"])
    # MetadataField of the adapter interface, without "tags", which osTicket does not have.
    known = {"status_ref", "priority_ref", "group_ref"}
    assert interface == known | {"assigned_staff_ref", "assigned_team_ref"}


def test_seeds_can_only_use_addresses_of_a_run() -> None:
    message = {"run_id": "run00001", "from": "a@run00001.example.test", "text": "Hello"}
    assert errors("CustomerMessage", message, TEST) == []
    assert errors("CustomerMessage", {**message, "from": "a@example.com"}, TEST) != []


def test_the_conversation_token_binds_the_addresses() -> None:
    """The approver signs the token, not the screen: it must cover what the screen shows."""
    start = TEXT.index("**Conversation token**")
    part = " ".join(TEXT[start : TEXT.index("**Writing.**", start)].split())
    for named in ("recipient address", "sender address", "sender name", "subject", "HMAC"):
        assert named in part, named
    assert "same for both keys" in part


def test_the_reading_key_gets_no_address() -> None:
    start = TEXT.index("#### `POST /tickets/{id}/reply-context`")
    part = " ".join(TEXT[start : TEXT.index("#### `POST /tickets/{id}/replies`", start)].split())
    assert "With key R its three texts are empty" in part
    assert "With key A they are always filled" in part
