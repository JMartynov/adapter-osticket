"""A very small browser for osTicket's staff panel, used as an admin would use it."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from types import TracebackType

import httpx
from stand import Secret

# osTicket 1.16.6 sends its login page with this status.
LOGIN_FORM_STATUS_1_16 = 422


class PanelError(AssertionError):
    pass


class StaffPanel:
    def __init__(self, base_url: str, transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(
            base_url=base_url, follow_redirects=True, timeout=30, transport=transport
        )

    def __enter__(self) -> StaffPanel:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._http.close()

    def page(self, path: str) -> str:
        response = self._http.get(path)
        if response.status_code != LOGIN_FORM_STATUS_1_16:
            response.raise_for_status()
        return response.text

    def post(self, path: str, fields: Mapping[str, str]) -> str:
        token = _csrf(self.page(path))
        response = self._http.post(path, data={"__CSRFToken__": token, **fields})
        response.raise_for_status()
        return response.text

    def login(self, user: str, password: Secret) -> None:
        self.post("/scp/login.php", {"do": "scplogin", "userid": user, "passwd": password})
        if "logout.php" not in self.page("/scp/index.php"):
            raise PanelError("the staff login did not work")

    def create_api_key(self, client_ip: str) -> str:
        """Creates a key as Admin Panel > Manage > API Keys does and returns it."""
        self.post(
            "/scp/apikeys.php?a=add",
            {"do": "add", "a": "add", "ipaddr": client_ip, "isactive": "1"}
            | {"can_create_tickets": "1", "notes": "local test stand"},
        )
        ids = re.findall(r"apikeys\.php\?id=(\d+)", self.page("/scp/apikeys.php"))
        if not ids:
            raise PanelError("the API key was not created")
        page = self.page(f"/scp/apikeys.php?id={max(map(int, ids))}")
        key = re.search(r"<td>\s*([0-9A-Z]{32,64})\s", page)
        if key is None:
            raise PanelError("the API key is not shown")
        return Secret(key.group(1))

    def edit_text_field(self, ticket_id: int, field_id: int, value: str) -> None:
        """Changes one field of a ticket in the dialog that opens when it is clicked."""
        path = f"/scp/ajax.php/tickets/{ticket_id}/field/{field_id}/edit"
        field = re.search(r'<input type="text"[^>]*?name="([^"]+)"', self.page(path), re.DOTALL)
        if field is None:
            raise PanelError("the dialog has no text field")
        token = _csrf(self.page(f"/scp/tickets.php?id={ticket_id}"))
        response = self._http.post(path, data={"__CSRFToken__": token, field.group(1): value})
        if response.status_code != 201:
            raise PanelError("osTicket did not change the field")

    def installable_plugins(self) -> str:
        return html.unescape(self.page("/scp/plugins.php?a=add"))


def _csrf(page: str) -> str:
    found = re.search(r'name="__CSRFToken__"\s+value="([^"]+)"', page)
    if found is None:
        raise PanelError("no form token on the page")
    return found.group(1)
