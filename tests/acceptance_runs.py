"""Plays one case of the ticket set for a test."""

from __future__ import annotations

import asyncio
from collections.abc import Collection

from acceptance.agent import Agent, ScriptedAgent
from acceptance.play import play
from acceptance.route import DirectRoute
from acceptance.stages import Played
from acceptance.stand import EmulatorStand
from ticket_set.loader import load
from ticket_set.schema import Scenario

DATA = load()
SCENARIOS = {s.id: s for s in DATA.scenarios}
VPN = "it_vpn_after_password_change"


def run(
    case: str | Scenario,
    agent: Agent | None = None,
    stand: EmulatorStand | None = None,
    faults: Collection[str] = (),
) -> Played:
    scenario = SCENARIOS[case] if isinstance(case, str) else case
    stand = stand or EmulatorStand(DATA, faults=faults)
    return asyncio.run(play(scenario, stand, DirectRoute(stand, agent or ScriptedAgent())))


def failed(played: Played) -> dict[str, str]:
    return {s.name: s.detail for s in played.stages if s.result == "FAIL"}
