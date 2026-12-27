"""The example files for Claude load as they are and hold no key."""

from __future__ import annotations

import json
from pathlib import Path

from saf_core.config import load_config, load_core_settings
from saf_mcp_server.auth import load_mcp_section

from saf_adapter_osticket.config import READING_KEY_ENV, parse_settings

EXAMPLES = Path(__file__).parents[2] / "examples/claude-mcp"


def test_the_configuration_loads() -> None:
    config = load_config(EXAMPLES / "saf.yaml")
    settings = parse_settings(config.adapter.settings)
    assert settings.mode == "live" and settings.verify_tls
    assert settings.customer_replies is None and settings.apply_fields == ()
    load_core_settings(config)
    assert settings.internal_knowledge_scope in load_mcp_section(config).acl_scopes


def test_the_example_shows_the_attachment_section_switched_off() -> None:
    section = load_mcp_section(load_config(EXAMPLES / "saf.yaml"))
    assert "attachments" in section.model_fields_set and section.support_chat is None
    assert section.attachment_settings.enabled is False


def test_claude_gets_the_key_only_by_name() -> None:
    entry = json.loads((EXAMPLES / ".mcp.json").read_text("utf-8"))["mcpServers"]
    (server,) = entry.values()
    assert server["env"] == {READING_KEY_ENV: "${" + READING_KEY_ENV + "}"}
    assert "saf-mcp-server" in server["args"]
