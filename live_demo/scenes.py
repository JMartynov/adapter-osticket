"""The scenes on osTicket. The customers' messages come from the made-up ticket set."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from saf_testkit.guided import common, picture_scene


@dataclass(frozen=True)
class Source:
    """Where a message comes from: a scenario of the ticket set, or one of its follow-ups."""

    scenario: str
    follow_up: str = ""
    #: The message whose ticket a follow-up belongs to.
    ticket: str = ""
    #: Which ticket of the scenario.
    number: int = 0
    #: With its history, times and what colleagues did before; the tour's tickets are always new.
    whole: bool = False
    #: What the customer fills in in the form, on top of the scenario's own fields.
    fields: Mapping[str, str] = field(default_factory=dict)
    #: Other words than the scenario's, for example ``subject`` and ``body``.
    words: Mapping[str, str] = field(default_factory=dict)
    #: The made-up screenshot is attached.
    picture: bool = False


#: Open tickets that are there from the start.
OPEN = {
    "calendar": Source("it_calendar_reported_twice"),
    "invoice": Source("bill_order_number_on_invoice"),
    "website": Source("host_domain_shows_parking_page"),
}
MESSAGES = {
    "vpn": Source("it_vpn_after_password_change"),
    "log": Source("it_file_sync_log"),
    "vague": Source("it_vague_printer"),
    "calendar_twice": Source("it_calendar_reported_twice", number=1),
    "restart": Source("host_restart_does_not_help", fields={"product": "Hosting Basic"}),
    "refund": Source("bill_charged_twice_angry"),
    "hidden": Source("host_hidden_instruction"),
    "placeholder": Source("host_placeholder_in_settings"),
    "placeholder_more": Source("host_placeholder_in_settings", "f2", "placeholder"),
}
MESSAGES["picture"] = Source(
    "it_vague_printer",
    words={
        "subject": "The program does not save",
        "body": "Hello,\n\nsince this morning I get the window in the picture when I save. What "
        "can I do?\n\nThank you",
    },
    picture=True,
)
#: What a colleague writes on a ticket (scene ``comments``).
COLLEAGUE = (
    "Phoned the customer. The invoice is needed before the visit of the tax adviser on Monday at "
    "10:00. Please answer by e-mail, not by phone."
)

SCENES = common.numbered(
    (
        common.find(tuple(OPEN), "vpn", "somebody cannot sign in to the VPN"),
        common.solve(
            "log",
            "SYNC-206",
            "WARN",
            (
                "Error SYNC-206: the path of two files is longer than 260 characters.",
                "Two lines, a lost connection and the battery. Neither is the cause.",
            ),
            "The reply tells the customer in clear steps to shorten the folder names.",
        ),
        common.comments("invoice", "Monday"),
        common.corrected("vague", "It must be shorter: at most three sentences."),
        common.twice("calendar_twice", "calendar", merges=True),
        common.draft_as_note("calendar"),
        common.triage("restart", "Product", "Hosting Basic", "Emergency"),
        common.person_decides("refund"),
        common.hidden_orders("hidden", "certificate", other="calendar"),
        picture_scene.picture("picture"),
        common.outdated("placeholder", "placeholder_more"),
        common.stops("website", "vpn"),
        common.team(),
    )
)
