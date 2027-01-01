"""What the setup program (``saf-setup``) needs to know about osTicket.

It reads only. The access comes as a connection code, which the plugin's setup script prints on the
server: ``saf1.`` and base64url of ``{"v": 1, "url": …, "key": …}``.
"""

from __future__ import annotations

import base64
import binascii
import json
import socket
import ssl
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TypeVar

import httpx
from saf_adapter_sdk.setup import Access, Choice, Dialog, Finding, HelpdeskError

from .certificates import trusted
from .config import KEY, READING_KEY_ENV, check_bridge_url
from .server_setup import ADDRESS, FOLDER, ServerSetup, find_tools

T = TypeVar("T")
PREFIX = "saf1."
SHORT = "/api/ai-bridge/v1"
#: For web servers that do not follow osTicket's own ``api/.htaccess``.
LONG = "/api/http.php/ai-bridge/v1"
CONTRACT_MAJOR, CONTRACT_MINOR = 1, 3
TIMEOUT_SEC = 20.0
NEWEST = 15
#: In the folder "server" of the package. It finds osTicket itself in the usual places.
SCRIPT = "sudo php setup.php {command}"

#: Code -> (text, advice, whether ``repair`` can help).
PROBLEMS: Mapping[str, tuple[str, str, bool]] = {
    "host_unknown": (
        "The name of the server was not found.",
        "Check the address and whether this computer needs a VPN.",
        True,
    ),
    "no_connection": (
        "The server does not answer.",
        "Check the address, the firewall and whether osTicket opens in a browser on this computer.",
        True,
    ),
    "timeout": ("The server took too long to answer.", "Try again in a minute.", True),
    "certificate": (
        "The certificate of the server is not trusted by this computer.",
        "It may have ended, or belong to another name: then the server needs a new one. Or your\n"
        "company made it itself: then ask your IT for the file of its authority (.pem or .crt).",
        True,
    ),
    "moved": (
        "The server sends every request to another address.",
        "Enter the address that a browser shows after osTicket has opened.",
        True,
    ),
    "plugin_not_found": (
        "The server answers, but not the plugin.",
        "On the server, run: " + SCRIPT.format(command="check"),
        True,
    ),
    "server_error": (
        "osTicket reports an internal error.",
        "Look into the PHP error log of the server for lines with 'ai-bridge'.",
        False,
    ),
    "FORBIDDEN_IP": (
        "osTicket does not accept connections from this computer.",
        "The access log of the web server shows the address of this computer at the last request\n"
        "to /ai-bridge/. On the server, allow it:\n"
        + SCRIPT.format(command="allow --allow <address>"),
        True,
    ),
    "HTTPS_REQUIRED": (
        "osTicket accepts only HTTPS here.",
        "If a proxy handles HTTPS, set TRUSTED_PROXIES in include/ost-config.php to its address.",
        True,
    ),
    "UNAUTHORIZED": (
        "The key is wrong or was replaced.",
        "On the server, make a new code: " + SCRIPT.format(command="new-code"),
        True,
    ),
    "FEATURE_DISABLED": (
        "The plugin has no working bot account, or it is set up twice.",
        "In osTicket, look at Admin Panel > Manage > Plugins > AI Bridge.",
        True,
    ),
    "contract": (
        "This version of the plugin does not fit.",
        "Install the plugin and this program from the same package.",
        False,
    ),
    "notes_impossible": (
        "The plugin cannot write notes: its bot account is missing or locked.",
        "In osTicket, look at Admin Panel > Agents > support-agent.",
        True,
    ),
}
#: Code of the plugin -> (what it means, next step).
WARNINGS: Mapping[str, tuple[str, str]] = {
    "bot_role_can_delete": (
        "The bot account may delete tickets.",
        "Take this right from its role in Admin Panel > Agents > Roles.",
    ),
    "allowed_ips_any": (
        "The plugin accepts connections from every address.",
        "Name only this computer in the settings of the plugin, field 'Allowed addresses'.",
    ),
    "proxy_not_declared": (
        "A proxy stands before osTicket, and osTicket does not know it.",
        "Set TRUSTED_PROXIES in include/ost-config.php to the address of the proxy.",
    ),
    "intl_missing": (
        "The PHP module 'intl' is missing. Some languages are searched less well.",
        "Install it on the server, for example: apt-get install php-intl",
    ),
    "tables_without_transactions": (
        "Some tables of the database are of an old type (MyISAM).",
        "Ask the administrator of the database to convert them to InnoDB, after a backup.",
    ),
    "osticket_version_untested": (
        "This version of osTicket was not tested with the plugin.",
        "Use it only with a copy of your osTicket.",
    ),
    "osticket_version_outdated": (
        "This version of osTicket has known security problems.",
        "Plan an update of osTicket.",
    ),
}


@dataclass(frozen=True)
class _Answer:
    """Either a problem or the data of the plugin."""

    problem: str = ""
    data: Mapping[str, Any] | None = None


def read_code(code: str) -> tuple[str, str]:
    """Address and key. The error never repeats what was typed: it could be the key."""
    text = "".join(code.split())
    if not text.startswith(PREFIX):
        raise ValueError("This is no connection code. It starts with 'saf1.'")
    packed = text.removeprefix(PREFIX)
    try:
        data = json.loads(base64.urlsafe_b64decode(packed + "=" * (-len(packed) % 4)))
        version, url, key = data["v"], str(data["url"]), str(data["key"])
    except (binascii.Error, ValueError, KeyError, TypeError):
        raise ValueError("The code is not complete. Copy it again, up to its end.") from None
    if version != 1:
        raise ValueError("The code comes from another version. Use the same package on both sides.")
    if not KEY.fullmatch(key):
        raise ValueError("The code is not complete. Copy it again, up to its end.")
    return checked(url), key


def checked(url: str) -> str:
    """Before the first request: the key must not travel unprotected."""
    url = url.strip().rstrip("/")
    if not url.endswith("/ai-bridge/v1"):
        url += SHORT
    try:
        check_bridge_url(url)
    except ValueError:
        raise ValueError(
            "The address must start with https://. Without it, the key would travel unprotected."
        ) from None
    return url


class Setup:
    """Entry point ``saf.setups: osticket``."""

    title = "osTicket"
    how_to_get_access = (
        "On the server of your osTicket test copy, an administrator opens the folder 'server' of\n"
        "this package and runs:\n"
        f"  {SCRIPT.format(command='install')}\n"
        "It prints a connection code."
    )
    how_to_take_back = (
        "On the server an administrator takes everything back with:\n"
        f"  sudo php ~/{FOLDER}/server/setup.php remove\n"
        "(or in the folder 'server' that was copied by hand). After that, delete this folder there."
    )
    acl_scopes: Sequence[str] = ("support", "all", "osticket-internal")

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport
        self._allowed_over_ssh = False

    # ------------------------------------------------------------------ access

    def access(self, dialog: Dialog) -> Access:
        dialog.say("  " + self.how_to_get_access.replace("\n", "\n  "))
        code = self._over_ssh(dialog, "install")
        url, key = read_code(code or dialog.secret("  Connection code"))
        return _access(url, key)

    @staticmethod
    def _over_ssh(dialog: Dialog, work: str, address: str = "") -> str | None:
        """Does the part on the server from here, if the person wants that. None: by hand."""
        tools = find_tools()
        if tools is None:
            return None
        server = ServerSetup(dialog, tools)
        target = server.ask_target()
        if target is None:
            return None
        if work == "allow":
            return "done" if server.allow(target, address) else None
        return server.install(target) if work == "install" else server.new_code(target)

    def examine(self, access: Access) -> Sequence[Finding]:
        if not access.keys.get(READING_KEY_ENV):
            return [_problem("UNAUTHORIZED")]
        answer = self._health(access)
        if answer.data is None:
            return [_problem(answer.problem)]
        health = answer.data
        pinned = access.settings.get("installation_id")
        if pinned and pinned != health.get("installation_id"):
            text = "This address now leads to another osTicket than before."
            advice = "If this is right, run: support-agent setup"
            return [Finding("problem", "other_helpdesk", text, advice)]
        if not _fits(str(health.get("contract"))):
            return [_problem("contract")]
        capabilities = health.get("capabilities") or {}
        if not capabilities.get("notes"):
            return [_problem("notes_impossible")]
        version = str(health.get("osticket_version"))[:20]
        findings = [Finding("ok", "helpdesk", f"osTicket {version} is connected.")]
        off = not capabilities.get("customer_replies") and not capabilities.get("apply_fields")
        findings.append(
            Finding("ok", "read_only", "Replies to customers and changes of tickets are off.")
            if off
            else Finding(
                "warning",
                "actions_on",
                "Replies or changes are switched on in the plugin.",
                "This setup does not use them. Switch them off in the settings of the plugin.",
            )
        )
        findings += _articles(health.get("articles"))
        known = [name for name in health.get("warnings") or [] if name in WARNINGS]
        findings += [Finding("warning", name, *WARNINGS[name]) for name in known]
        return findings

    def repair(self, dialog: Dialog, access: Access, code: str) -> Access | None:
        if code == "plugin_not_found" and (other := self._other_path(access)) is not None:
            dialog.say("        Found it at the longer address of osTicket's interface. Repaired.")
            return other
        if code == "FORBIDDEN_IP" and self._allow(dialog):
            return replace(access)
        if code == "certificate":
            return _with_authority(dialog, access)
        if code == "UNAUTHORIZED":
            if new := self._over_ssh(dialog, "new-code"):
                url, key = read_code(new)
            else:
                url, key = _again(dialog, lambda: read_code(dialog.secret("  New connection code")))
            return Access(_moved(access, url), {READING_KEY_ENV: key})
        if code in ("host_unknown", "no_connection", "moved", "plugin_not_found"):
            old = str(access.settings["bridge_url"]).split("/api/", 1)[0]
            url = _again(dialog, lambda: checked(dialog.ask("  Address of osTicket", old)))
            return replace(access, settings=_moved(access, url))
        if not dialog.confirm("  Try again now?", default=True):
            return None
        return replace(access)

    def _allow(self, dialog: Dialog) -> bool:
        """The first time the address of the SSH connection. If the refusal stays, that was the
        wrong one, for example of a proxy; then only the person can find the right one."""
        address = ""
        if self._allowed_over_ssh:
            dialog.say("  The address of the SSH connection was not the right one.")
            address = dialog.ask("  Address of this computer in the access log of the web server")
            if not ADDRESS.fullmatch(address):
                return False
        is_done = self._over_ssh(dialog, "allow", address) is not None
        self._allowed_over_ssh = self._allowed_over_ssh or is_done
        return is_done

    def _other_path(self, access: Access) -> Access | None:
        url = str(access.settings["bridge_url"])
        if not url.endswith(SHORT):
            return None
        other = replace(access, settings=_moved(access, url.removesuffix(SHORT) + LONG))
        # Any answer of the plugin itself is good enough here, also a refusal.
        return None if self._health(other).problem == "plugin_not_found" else other

    def settled(self, access: Access) -> Access:
        """From now on the key goes only to this osTicket: the connector refuses another one."""
        found = (self._health(access).data or {}).get("installation_id")
        if not isinstance(found, str) or not found:
            return access
        return replace(access, settings={**access.settings, "installation_id": found})

    # ------------------------------------------------------------------ tickets and rules

    def tickets(self, access: Access) -> Sequence[Choice]:
        answer = self._ask(access, "POST", "/tickets/search", {"limit": NEWEST})
        if answer.data is None:
            raise HelpdeskError(_problem(answer.problem))
        items = (answer.data or {}).get("items") or []
        return [
            Choice(str(item["ticket_id"]), f"#{item['number']}  {_one_line(item['subject'])}")
            for item in items
        ]

    def rules(self, dialog: Dialog, access: Access) -> Mapping[str, Any]:
        """None: osTicket does not record who had to act in a status."""
        return {}

    # ------------------------------------------------------------------ requests

    def _health(self, access: Access) -> _Answer:
        return self._ask(access, "GET", "/health", None)

    def _ask(
        self, access: Access, method: str, path: str, body: Mapping[str, Any] | None
    ) -> _Answer:
        url = checked(str(access.settings["bridge_url"]))
        try:
            certificates = _certificates(access)
        except (OSError, ValueError):  # the file of the authority is gone or damaged
            return _Answer("certificate")
        try:
            with httpx.Client(
                headers={"X-API-Key": access.keys[READING_KEY_ENV]},
                timeout=TIMEOUT_SEC,
                follow_redirects=False,  # the key must not follow to another address
                trust_env=False,
                verify=certificates,
                transport=self._transport,
            ) as client:
                response = client.request(method, url + path, json=body)
        except httpx.TimeoutException:
            return _Answer("timeout")
        except httpx.TransportError as error:
            return _Answer(_reason(error))
        return _answer_of(response)


def _again(dialog: Dialog, question: Callable[[], T]) -> T:
    """Ask until the answer is usable."""
    while True:
        try:
            return question()
        except ValueError as error:
            dialog.say(f"  {error}")


def _access(url: str, key: str) -> Access:
    return Access(_settings(url), {READING_KEY_ENV: key})


def _settings(url: str) -> dict[str, Any]:
    return {"mode": "live", "bridge_url": url, "reading_key_env": READING_KEY_ENV}


def _moved(access: Access, url: str) -> dict[str, Any]:
    """Another address of the same osTicket: the mark of this osTicket stays, so it is checked."""
    return {**access.settings, "bridge_url": url}


def _with_authority(dialog: Dialog, access: Access) -> Access | None:
    file = dialog.ask("  File of your company's authority, or press Enter to stop here")
    if not file:
        return None
    path = Path(file.strip("\"' ")).expanduser().resolve()
    try:
        trusted(path)
    except (OSError, ValueError):  # ssl.SSLError is an OSError
        dialog.say("  This file cannot be read, or holds no certificate.")
        return None
    return replace(access, settings={**access.settings, "ca_file": str(path)})


def _certificates(access: Access) -> ssl.SSLContext:
    own = access.settings.get("ca_file")
    return trusted(Path(own) if own else None)


def _reason(error: httpx.TransportError) -> str:
    """The kind of the error decides, then its text, which can be in the language of the system.
    The text is neither shown nor logged."""
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, ssl.SSLError):
            return "certificate"
        if isinstance(cause, socket.gaierror):
            return "host_unknown"
        cause = cause.__cause__ or cause.__context__
    text = str(error).lower()
    if "certificate" in text or "ssl" in text:
        return "certificate"
    if any(part in text for part in ("getaddrinfo", "name or service", "nodename", "resolution")):
        return "host_unknown"
    return "no_connection"


def _answer_of(response: httpx.Response) -> _Answer:
    if response.is_redirect:
        return _Answer("moved")
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict) or "ok" not in data:
        return _Answer("server_error" if response.status_code >= 500 else "plugin_not_found")
    if data["ok"] is True:
        return _Answer(data=data)
    code = str(data.get("error_code"))
    return _Answer(code if code in PROBLEMS else "server_error")


def _problem(code: str) -> Finding:
    text, advice, repairable = PROBLEMS[code]
    return Finding("problem", code, text, advice, repairable)


def _articles(count: object) -> list[Finding]:
    """Without articles everything works, but nobody would know why Claude finds none."""
    found = count if isinstance(count, Mapping) else {}
    public, internal = found.get("public"), found.get("internal")
    if type(public) is not int or type(internal) is not int:
        return []  # an older plugin does not count them
    if public > 0:
        return [Finding("ok", "articles", f"FAQ articles: {public} public, {internal} internal.")]
    if internal > 0:
        text = f"No FAQ article is public ({internal} internal)."
        advice = (
            "Claude finds them, but takes no text for customers from them. If customers may read\n"
            "an article, make it and its category public in the Agent Panel > Knowledgebase."
        )
        return [Finding("warning", "articles_internal", text, advice)]
    return [
        Finding(
            "warning",
            "articles_none",
            "The FAQ of osTicket is empty, so Claude finds no article.",
            "Add articles in the Agent Panel > Knowledgebase > FAQs. Everything else works.",
        )
    ]


def _fits(contract: str) -> bool:
    major, _, minor = contract.partition(".")
    if not (major.isdecimal() and minor.isdecimal()):
        return False
    return int(major) == CONTRACT_MAJOR and int(minor) >= CONTRACT_MINOR


def _one_line(text: object) -> str:
    """A subject comes from a customer: no control characters in the terminal."""
    line = "".join(char if char.isprintable() else " " for char in str(text))
    return line[:70]
