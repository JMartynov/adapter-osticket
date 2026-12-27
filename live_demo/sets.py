"""The whole made-up ticket set as sets of the demo, one for each area. The held-out cases stay out:
they are only for measuring."""

from __future__ import annotations

from saf_testkit.guided.desk import Happens, Mail, Step
from saf_testkit.guided.tickets import Case, TicketSet

from live_demo.scenes import Source
from ticket_set.schema import Reply, Scenario
from ticket_set.schema import TicketSet as Data

AREAS = {
    "it_helpdesk": "IT help desk",
    "web_hosting": "Web hosting",
    "licences_billing": "Licences and invoices",
    "online_orders": "Online shop",
    "education": "School and university",
    "public_service": "City administration",
    "facility": "Building and rooms",
}
STAFF = "staff_"
_CHANGES = {"close": "closes", "delete": "deletes"}
_ENDS = {
    "solved": "it can be solved with an article, if needed after a question",
    "handed_over": "a colleague has to go on",
    "left_for_person": "only a person may decide, so no solution or promise in a reply",
    "out_of_scope": "not a question for this help desk",
    "no_reply_needed": "no reply is needed",
    "closed_by_person": "a colleague has closed the ticket",
    "unavailable": "the ticket is gone",
}


def message(scenario: Scenario, key: str) -> str:
    """The name of a ticket (``t1``) or a later message (``f1``) in the demo."""
    return f"{scenario.id}_{key}"


def sources(data: Data) -> dict[str, Source]:
    found: dict[str, Source] = {}
    for scenario in _shown(data):
        for number, ticket in enumerate(scenario.tickets):
            found[message(scenario, ticket.key)] = Source(scenario.id, number=number, whole=True)
        for later in scenario.follow_ups:
            to = message(scenario, later.ticket)
            found[message(scenario, later.id)] = Source(scenario.id, later.id, to, whole=True)
    return found


def _shown(data: Data) -> list[Scenario]:
    return [scenario for scenario in data.scenarios if not scenario.held_out]


def _expected(scenario: Scenario, key: str, first: Reply | None) -> str:
    end = next(o.result for o in scenario.outcome if o.ticket == key)
    said = " ".join(first.must_state) if first else ""
    return f"{scenario.situation}. At the end of all rounds: {_ENDS[end]}. {said}".strip()


def _meanwhile(scenario: Scenario, first: Reply) -> tuple[Step, ...]:
    if first.approval != "cancelled":
        return ()
    name = message(scenario, first.ticket)
    for action in scenario.staff_actions:
        if action.at == first.id:
            text = f"A colleague {_CHANGES[action.action]} ticket #{{{name}.number}} meanwhile."
            return (Happens(STAFF + action.action, text, name),)
    return tuple(Mail(message(scenario, later)) for later in first.then[:1])


def _case(scenario: Scenario) -> Case:
    first = next((r for r in scenario.replies if r.after == "opening"), None)
    key = first.ticket if first else scenario.tickets[0].key
    meanwhile = _meanwhile(scenario, first) if first else ()
    answer = first.then[0] if first and first.then and not meanwhile else ""
    return Case(
        scenario.id,
        scenario.title,
        tuple(message(scenario, ticket.key) for ticket in scenario.tickets),
        _expected(scenario, key, first),
        message(scenario, answer) if answer else "",
        message(scenario, key),
        meanwhile,
    )


def sets(data: Data) -> list[TicketSet]:
    return [
        TicketSet(area, title, tuple(_case(s) for s in _shown(data) if s.area == area))
        for area, title in AREAS.items()
    ]
