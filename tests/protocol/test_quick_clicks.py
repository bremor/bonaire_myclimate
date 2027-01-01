"""Commands given in quick succession end as the same ones given one at a time.

The queue merges waiting commands and replaces a switch not sent yet, to
save posts: neither may change where the unit ends up. Every pair of
actions runs on a simulated unit three ways, and the slow one is the
expected result, so no expectation is written by hand.
"""

import asyncio
import enum
import itertools
import unittest
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace

from myclimate import climate_controls, commands
from myclimate.client import MyClimateClient
from myclimate.errors import InvalidCommandError, InvalidCommandReason, MyClimateError
from myclimate.messages import decode
from myclimate.models import ApplianceType, Installation, ZoneInfo
from myclimate.queue import CommandQueue

from tests.fixtures import load_fixture
from tests.protocol.fakes import FAST, FakeChannel
from tests.sim.unit import SimulatedUnit

INSTALLATION = Installation.from_xml(decode(load_fixture("installation.xml")))
HEAT_EVAP = Installation.from_xml(decode(load_fixture("installation_heat_evap.xml")))


class Pace(enum.Enum):
    SLOW = "each waits for the one before"
    TOGETHER = "all waiting before the first is sent"
    IN_FLIGHT = "the rest while the first is in flight"


Action = Callable[[MyClimateClient, ZoneInfo], dict[str, str]]


def refuse_unlisted(offered: bool) -> None:
    """Home Assistant refuses what the entity does not offer."""
    if not offered:
        raise InvalidCommandError(InvalidCommandReason.UNSUPPORTED, "Not offered")


def heat(client: MyClimateClient, zone: ZoneInfo) -> dict[str, str]:
    return commands.heat(INSTALLATION, zone, client.last_modes)


def cool(client: MyClimateClient, zone: ZoneInfo) -> dict[str, str]:
    return commands.cool(INSTALLATION, zone, client.last_modes)


def temperature(value: int, choose: Action | None = None) -> Action:
    def build(client: MyClimateClient, zone: ZoneInfo) -> dict[str, str]:
        if choose is not None:
            return commands.with_temperature(choose(client, zone), zone, value)
        refuse_unlisted(
            not zone.is_on
            or (
                zone.type in (ApplianceType.HEAT, ApplianceType.COOL)
                and zone.mode not in (None, "fan")
            )
        )
        return commands.with_temperature({}, zone, value)

    return build


def operation(value: str) -> Action:
    def build(client: MyClimateClient, zone: ZoneInfo) -> dict[str, str]:
        refuse_unlisted(value in climate_controls.operations(zone))
        return climate_controls.set_operation(zone, value)

    return build


def level(value: str) -> Action:
    def build(client: MyClimateClient, zone: ZoneInfo) -> dict[str, str]:
        refuse_unlisted(value in climate_controls.levels(zone))
        return climate_controls.set_level(zone, value)

    return build


def zones(preset: str) -> Action:
    return lambda client, zone: climate_controls.set_zone_preset(
        INSTALLATION, zone, preset
    )


ACTIONS: dict[str, Action] = {
    "on": lambda client, zone: commands.turn_on(),
    "off": lambda client, zone: commands.turn_off(),
    "heat": heat,
    "cool": cool,
    "fan only": lambda client, zone: commands.fan_only(INSTALLATION, zone),
    "21": temperature(21),
    "25": temperature(25),
    "heat at 20": temperature(20, heat),
    "cool at 26": temperature(26, cool),
    "econ": operation("econ"),
    "boost": operation("boost"),
    "level 5": level("5"),
    "zone 1": zones("1"),
    "zone 2": zones("2"),
    "zones 1,2": zones("1,2"),
}


# On a unit with heat and evap.
EVAP_ACTIONS: dict[str, Action] = {
    "off": lambda client, zone: commands.turn_off(),
    "heat": lambda client, zone: commands.heat(HEAT_EVAP, zone, client.last_modes),
    "cool": lambda client, zone: commands.cool(HEAT_EVAP, zone, client.last_modes),
    "fan only": lambda client, zone: commands.fan_only(HEAT_EVAP, zone),
    "manual": operation("manual"),
    "boost": operation("boost"),
    "thermo": operation("thermo"),
    "level 3": level("3"),
    "level 6": level("6"),
    "zone 1": lambda client, zone: climate_controls.set_zone_preset(
        HEAT_EVAP, zone, "1"
    ),
}


class TestQuickClicks(unittest.IsolatedAsyncioTestCase):
    actions = ACTIONS
    installation = INSTALLATION
    installation_fixture = "installation.xml"

    async def run_actions(self, names: tuple[str, ...], start: str, pace: Pace):
        """Where the unit ends up, and what each action's caller got."""
        unit = SimulatedUnit(installation=self.installation_fixture, zone_info=start)
        link = FakeChannel(unit)
        tasks: list[asyncio.Task] = []

        def create_task(coro, name):
            tasks.append(asyncio.create_task(coro, name=name))
            return tasks[-1]

        async def no_targets():
            return []

        # The real client and queue; only the session is in memory.
        client = MyClimateClient(
            targets=no_targets, on_state=lambda state: None, create_task=create_task
        )
        queue = CommandQueue(
            channel=link,
            zone_info=lambda: client.state.zone_info,
            create_task=create_task,
            on_pending=client._pending_changed,
            timings=replace(FAST, merge_window=0.0, command_deadline=20.0),
        )
        client._queue = queue
        link.queue = SimpleNamespace(
            zone_info_changed=lambda: client._zone_info_received(link.zone_info)
        )
        link.connect()
        # Started late rather than given a merge window, which a busy machine
        # could let pass between two actions: nothing would merge then.
        if pace is not Pace.TOGETHER:
            queue.start()
        if pace is Pace.IN_FLIGHT:
            link.gate = asyncio.Event()

        async def act(name: str) -> str:
            state = client.state
            try:
                # Built from what the user sees, as the entity does.
                shown = state.zone_info.with_fields(state.pending, self.installation)
                await client.send(self.actions[name](client, shown))
            except MyClimateError as error:
                return str(error.reason)
            return "ok"

        requests = []
        for name in names:
            requests.append(asyncio.create_task(act(name)))
            if pace is Pace.SLOW:
                await requests[-1]
            else:
                for _ in range(5):  # let the queue take it
                    await asyncio.sleep(0)
        if pace is Pace.TOGETHER:
            queue.start()
        elif link.gate is not None:
            link.gate.set()
        results = await asyncio.gather(*requests)
        await queue.stop()
        await asyncio.gather(*tasks, return_exceptions=True)

        remembered = {type_: dict(own) for type_, own in unit._remembered.items()}
        remembered[unit.state["type"]] = {
            name: unit.state.get(name) for name in ("mode", "setPoint", "zoneList")
        }
        return {
            "state": dict(unit.state),
            "remembered": remembered,
            "results": results,
            "held": dict(unit.held_set_points),
            "fan turned off": unit.fan_off_bug_triggered,
        }

    async def check(self, names: tuple[str, ...], start: str) -> None:
        slow, *quick = await asyncio.gather(
            *(self.run_actions(names, start, pace) for pace in Pace)
        )
        for pace, result in zip((Pace.TOGETHER, Pace.IN_FLIGHT), quick, strict=True):
            with self.subTest(" > ".join(names), start=start, pace=pace.value):
                self.assertEqual(result, slow)

    async def test_every_pair(self):
        for start in (
            "zoneinfo_heat.xml",
            "zoneinfo_heat_program.xml",
            "zoneinfo_cool.xml",
            "zoneinfo_off.xml",
        ):
            await asyncio.gather(
                *(
                    self.check(pair, start)
                    for pair in itertools.product(ACTIONS, repeat=2)
                )
            )

    async def test_heat_comes_back_in_a_mode_not_confirmed_yet(self):
        for mode in ("econ", "boost"):
            await self.check((mode, "cool", "heat"), "zoneinfo_heat.xml")

    async def test_zones_go_to_the_system_they_were_chosen_in(self):
        for start in ("zoneinfo_heat.xml", "zoneinfo_cool.xml"):
            for names in (
                ("zone 1", "cool", "zone 2"),
                ("zone 1", "heat", "zone 2"),
                ("cool", "zone 1", "heat"),
                ("heat", "zone 1", "cool"),
            ):
                await self.check(names, start)


class TestQuickEvapClicks(TestQuickClicks):
    actions = EVAP_ACTIONS
    installation = HEAT_EVAP
    installation_fixture = "installation_heat_evap.xml"

    async def test_every_pair(self):
        for start in (
            "zoneinfo_evap_manual.xml",
            "zoneinfo_evap_boost.xml",
            "zoneinfo_evap_thermo.xml",
            "zoneinfo_heat.xml",
        ):
            await asyncio.gather(
                *(
                    self.check(pair, start)
                    for pair in itertools.product(EVAP_ACTIONS, repeat=2)
                )
            )

    async def test_heat_comes_back_in_a_mode_not_confirmed_yet(self):
        for mode in ("boost", "thermo"):
            await self.check((mode, "heat", "cool"), "zoneinfo_evap_manual.xml")

    async def test_zones_go_to_the_system_they_were_chosen_in(self):
        for names in (("zone 1", "cool", "heat"), ("cool", "heat", "zone 1")):
            await self.check(names, "zoneinfo_heat.xml")


if __name__ == "__main__":
    unittest.main()
