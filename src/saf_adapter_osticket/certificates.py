"""Which certificates are trusted: those of this computer, as in a browser."""

from __future__ import annotations

import ssl
from pathlib import Path

import truststore


def trusted(ca_file: Path | None = None) -> ssl.SSLContext:
    """``ca_file``: one more authority, for example of the company. It replaces no other."""
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if ca_file is not None:
        context.load_verify_locations(cafile=str(ca_file))
    return context
