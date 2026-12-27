"""Finds texts that are not clearly invented.

Limits: a person's or company's name cannot be recognised by code. Customers come from one list of
invented people (customers.yaml), and well-known brands are on a list here; the rest is review.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

_TLD = "com|net|org|info|biz|io|dev|app|ai|eu|de|at|ch|fr|uk|us|nl|pl|cz|es|it|co|gov|edu|cloud"
_DOMAIN = re.compile(rf"\b(?:[a-z0-9-]+\.)+(?:{_TLD})\b", re.I)
_ADDRESS = re.compile(r"[\w.+-]+@([\w.-]+)|https?://([^\s/:<>\"']+)", re.I)
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_DATE = re.compile(r"\b(?:19|20)\d\d-\d\d-\d\d\b|\b\d{1,2}[./]\d{1,2}[./](?:19|20)\d\d\b")
_PHONE = re.compile(r"\+\d[\d ()/-]{6,}\d|\b0\d{2,4}[ /-]\d{4,}")
_SECRET = re.compile(
    r"\b(?:password|passwort|mot de passe|token|secret|api[ _-]?key)\s*[=:]\s*(\S+)", re.I
)
_KEY = re.compile(
    r"\b(?:sk|pat|ghp|xox[bp])[-_][\w-]{8,}|\bAKIA\w{12,}|\bAIza[\w-]{20,}|BEGIN [A-Z ]*PRIVATE KEY"
    r"|\b(?=\w*\d)(?=\w*[A-Za-z])\w{28,}\b"
)
_REFERENCE = re.compile(r"\b(?:order|bestellung|commande)\s+(?:number\s+)?([A-Z0-9-]*\d{4,})", re.I)
_BRAND = re.compile(
    r"\b(?:mongodb|hubspot|zendesk|microsoft|windows|outlook|office 365|google|gmail"
    r"|chrome|firefox|apple|iphone|macos|android|samsung|lenovo|dell|amazon|ebay|paypal|visa"
    r"|mastercard|klarna|dhl|ups|fedex|hermes|zoom|slack|moodle|adobe|wordpress|cisco|ikea|nike"
    r"|adidas|anthropic|claude|openai|chatgpt|facebook|instagram|whatsapp)\b",
    re.I,
)


#: What must not occur at all.
_NEVER = (
    ("IP address", _IP),
    ("absolute date", _DATE),
    ("phone number", _PHONE),
    ("looks like a key", _KEY),
    ("real brand", _BRAND),
)


def _hosts(text: str) -> Iterator[str]:
    yield from (address or url for address, url in _ADDRESS.findall(text))
    yield from _DOMAIN.findall(text)


def not_made_up(text: str) -> Iterator[str]:
    foreign = [h for h in _hosts(text) if not h.rstrip(".").endswith(".example.test")]
    yield from (f"address outside example.test: {host}" for host in foreign)
    if any(not value.startswith(("FAKE_", "TEST_")) for value in _SECRET.findall(text)):
        yield "a secret without FAKE_ or TEST_"
    real = [value for value in _REFERENCE.findall(text) if not value.startswith("TEST-")]
    yield from (f"a number without TEST-: {value}" for value in real)
    for what, pattern in _NEVER:
        yield from (f"{what}: {match.group(0)}" for match in pattern.finditer(text))
