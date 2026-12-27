"""Several pumps behind one proxy: who connects when, and that nobody is held up for long."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grundfos_ble import radio as radio_module
from custom_components.grundfos_ble.config_flow import GrundfosConfigFlow, PairOutcome
from custom_components.grundfos_ble.const import (
    ADVERT_STALE_SECONDS,
    CONF_CAPABILITIES,
    CONF_FAMILY,
    CONF_TYPE,
    DOMAIN,
    POLL_ADVERT_MAX_AGE,
)
from custom_components.grundfos_ble.radio import Purpose, Radio, async_get_radio, reach_of
from custom_components.grundfos_ble.repairs import NowSupportedFlow
from grundfos_ble import ConnectionLost
from grundfos_ble.testing import SimulatedPump

from .conftest import (
    ALL_CAPABILITIES,
    ENTRY_DATA,
    PROXY_SOURCE,
    PUMP_ADDRESS,
    SERVICE_DATA_BUTTON,
    FakeProxyScanner,
)
from .test_control import ALLOWED, MAX_LIMITER

READING, CHANGE = Purpose.READING, Purpose.CHANGE
ANY = frozenset
"""A reach that says nothing, so that the turn could be on any radio."""


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


# --- The queue ---


class Queue:
    """Drives a Radio and notes the order in which turns start."""

    def __init__(self) -> None:
        self.radio = Radio(asyncio.get_running_loop())
        self.started: list[str] = []
        self.ends: dict[str, asyncio.Event] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}

    async def ask(self, name: str, purpose: Purpose = READING, radios: str = "") -> None:
        """Ask for a turn; ``radios`` has a letter for each, none for unknown."""
        self.ends[name] = asyncio.Event()

        async def use() -> None:
            async with self.radio.turn(purpose, lambda: frozenset(radios)):
                self.started.append(name)
                await self.ends[name].wait()

        self.tasks[name] = asyncio.create_task(use())
        await _settle()

    async def end(self, name: str) -> None:
        self.ends[name].set()
        await self.tasks[name]
        await _settle()

    async def cancel(self, name: str) -> None:
        self.tasks[name].cancel()
        await asyncio.wait({self.tasks[name]})
        await _settle()


async def test_turns_are_taken_one_at_a_time_in_order() -> None:
    queue = Queue()
    for name in "abc":
        await queue.ask(name)
    assert queue.started == ["a"]
    await queue.end("a")
    assert queue.started == ["a", "b"]
    await queue.end("b")
    await queue.end("c")
    await queue.ask("d")
    assert queue.started == ["a", "b", "c", "d"]
    await queue.end("d")


async def test_a_change_goes_ahead_of_readings_but_not_for_ever() -> None:
    queue = Queue()
    await queue.ask("a")
    await queue.ask("b")
    await queue.ask("change", CHANGE)
    await queue.end("a")
    assert queue.started == ["a", "change"]
    with patch.object(radio_module, "CHANGE_HEAD_START", 0.0):  # b has waited longer than that
        await queue.ask("late change", CHANGE)
    await queue.end("change")
    assert queue.started == ["a", "change", "b"]
    await queue.end("b")
    await queue.end("late change")


async def test_a_turn_that_never_ends_holds_the_others_up_for_a_while_only() -> None:
    queue = Queue()
    with patch.object(radio_module, "TURN_LIMIT", 0.05):
        await queue.ask("stuck")
        await queue.ask("b")
        await queue.ask("c")
        assert queue.started == ["stuck"]
        await asyncio.sleep(0.07)
        assert queue.started == ["stuck", "b"]  # one more, not everyone at once
        await queue.end("stuck")  # no longer its turn to give away
        assert queue.started == ["stuck", "b"]
        await queue.end("b")
        assert queue.started == ["stuck", "b", "c"]
        await queue.end("c")


async def test_giving_up_leaves_the_queue_in_order() -> None:
    queue = Queue()
    for name in "abcd":
        await queue.ask(name)
    await queue.cancel("b")  # while waiting
    await queue.cancel("a")  # while it has its turn
    assert queue.started == ["a", "c"]
    # Its turn comes and it is cancelled in the same moment.
    queue.ends["c"].set()
    await queue.tasks["c"]
    queue.tasks["d"].cancel()
    await asyncio.wait({queue.tasks["d"]})
    await queue.ask("e")
    assert queue.started[-1] == "e"
    await queue.end("e")


async def test_cancelled_just_before_its_turn() -> None:
    queue = Queue()
    for name in "abc":
        await queue.ask(name)
    queue.ends["a"].set()
    queue.tasks["b"].cancel()  # its turn comes before it has noticed
    await queue.tasks["a"]
    await _settle()
    assert queue.started == ["a", "c"]
    await queue.end("c")


async def test_readings_hold_off_while_pairing_but_changes_do_not() -> None:
    queue = Queue()
    await queue.ask("running")
    with queue.radio.pairing(ANY):
        await queue.ask("reading")
        await queue.end("running")
        assert queue.started == ["running"]
        await queue.ask("change", CHANGE)
        assert queue.started == ["running", "change"]
        await queue.end("change")
        assert queue.started == ["running", "change"]
    await _settle()
    assert queue.started == ["running", "change", "reading"]
    await queue.end("reading")


async def test_a_long_pairing_does_not_hold_readings_off_for_ever() -> None:
    queue = Queue()
    with patch.object(radio_module, "PAIRING_LIMIT", 0.05), queue.radio.pairing(ANY):
        await queue.ask("reading")
        assert queue.started == []
        await asyncio.sleep(0.07)
        assert queue.started == ["reading"]
        await queue.end("reading")


async def test_pumps_without_a_radio_in_common_do_not_wait_for_each_other() -> None:
    queue = Queue()
    await queue.ask("a", radios="1")
    await queue.ask("b", radios="2")
    await queue.ask("c", radios="1")
    assert queue.started == ["a", "b"]
    await queue.end("b")
    assert queue.started == ["a", "b"]
    await queue.end("a")
    assert queue.started == ["a", "b", "c"]
    await queue.end("c")


async def test_a_pump_within_reach_of_two_radios_is_not_passed_for_ever() -> None:
    """It needs both; later ones that need one of them don't slip in before it."""
    queue = Queue()
    await queue.ask("a", radios="1")
    await queue.ask("both", radios="12")
    await queue.ask("b", radios="2")
    await queue.ask("c", radios="3")
    assert queue.started == ["a", "c"]
    await queue.end("a")
    assert queue.started == ["a", "c", "both"]
    await queue.end("both")
    assert queue.started == ["a", "c", "both", "b"]
    await queue.end("b")
    await queue.end("c")


async def test_a_turn_held_up_by_a_waiting_one_is_not_passed_either() -> None:
    queue = Queue()
    await queue.ask("a", radios="1")
    await queue.ask("b", radios="1")
    await queue.ask("both", radios="12")
    await queue.ask("d", radios="2")
    assert queue.started == ["a"]
    for name in ("a", "b", "both", "d"):
        await queue.end(name)
    assert queue.started == ["a", "b", "both", "d"]


async def test_an_unknown_radio_could_be_any() -> None:
    queue = Queue()
    await queue.ask("a", radios="1")
    await queue.ask("unknown")
    await queue.ask("b", radios="2")
    assert queue.started == ["a"]
    await queue.end("a")
    assert queue.started == ["a", "unknown"]
    await queue.end("unknown")
    await queue.end("b")


async def test_the_radios_are_looked_up_when_the_turn_comes() -> None:
    """The pump that waits is heard by another proxy by then."""
    queue = Queue()
    await queue.ask("a", radios="1")
    await queue.ask("b", radios="2")
    heard_by = {"1"}
    moved = asyncio.create_task(queue.radio.acquire(READING, lambda: frozenset(heard_by)))
    await _settle()
    heard_by.clear()
    heard_by.add("2")
    await queue.end("a")
    assert not moved.done()
    await queue.end("b")
    turn = await asyncio.wait_for(moved, 1)
    assert turn.radios == {"2"}
    queue.radio.release(turn)


async def test_pairing_holds_off_only_the_readings_it_could_meet() -> None:
    queue = Queue()
    with queue.radio.pairing(lambda: frozenset("1")):
        await queue.ask("near", radios="12")
        await queue.ask("far", radios="2")
        assert queue.started == ["far"]  # a reading that is held off holds nobody up
        await queue.end("far")
    await _settle()
    assert queue.started == ["far", "near"]
    await queue.end("near")


async def test_waiting_does_not_spin() -> None:
    """With the turn overdue and only readings held off by pairing, nothing is due until it ends."""
    queue = Queue()
    calls = 0
    real = queue.radio._next

    def counted() -> None:
        nonlocal calls
        calls += 1
        real()

    with (
        patch.object(radio_module, "TURN_LIMIT", 0.01),
        patch.object(queue.radio, "_next", counted),
    ):
        await queue.ask("stuck")
        with queue.radio.pairing(ANY):
            await queue.ask("reading")
            await asyncio.sleep(0.1)
            assert calls < 10
        await queue.end("stuck")
        await queue.end("reading")


# --- Pumps ---


class House:
    """Some simulated pumps, each with its entry, behind one proxy."""

    def __init__(self, hass: HomeAssistant, proxy: FakeProxyScanner) -> None:
        self.hass = hass
        self.proxy = proxy
        self.pumps: dict[str, HousePump] = {}
        self.entries: list[MockConfigEntry] = []
        self.at_once = 0
        self.most_at_once = 0

    async def add(self, count: int) -> list[Any]:
        for number in range(count):
            address = f"AA:BB:CC:DD:00:0{number}"
            pump = HousePump.alpha2go()
            assert isinstance(pump, HousePump)
            pump.connected = False
            pump.house = self
            self.pumps[address] = pump
            data = {
                **ENTRY_DATA,
                "address": address,
                CONF_FAMILY: 52,
                CONF_TYPE: 6,
                CONF_CAPABILITIES: ALL_CAPABILITIES,
            }
            entry = MockConfigEntry(
                domain=DOMAIN, title=f"Pump {number}", unique_id=address, data=data, options=ALLOWED
            )
            entry.add_to_hass(self.hass)
            self.entries.append(entry)
        for entry in self.entries:
            if entry.state.name == "NOT_LOADED":
                assert await self.hass.config_entries.async_setup(entry.entry_id)
        await self.hass.async_block_till_done()
        return [entry.runtime_data for entry in self.entries]

    async def advertise(self) -> None:
        for address in self.pumps:
            self.proxy.inject(address)
        await self.hass.async_block_till_done(wait_background_tasks=True)


class HousePump(SimulatedPump):
    """A simulated pump that counts the links of its house and can hang."""

    last_source: str | None = PROXY_SOURCE
    house: House
    hangs: asyncio.Event | None = None
    unreadable = False

    async def connect(self) -> None:
        self.house.at_once += 1
        self.house.most_at_once = max(self.house.most_at_once, self.house.at_once)
        try:
            await asyncio.sleep(0.001)
            if self.hangs is not None:
                await asyncio.wait_for(self.hangs.wait(), 5)
            await super().connect()
        except BaseException:
            self.house.at_once -= 1
            raise

    async def request(self, telegram: Any, **kwargs: Any) -> Any:
        if self.unreadable:
            raise ConnectionLost("dropped")
        return await super().request(telegram, **kwargs)

    async def disconnect(self) -> None:
        if self.connected:
            self.house.at_once -= 1
        await super().disconnect()


@pytest.fixture
def house(hass: HomeAssistant, proxy: FakeProxyScanner) -> Generator[House]:
    built = House(hass, proxy)
    with (
        patch(
            "custom_components.grundfos_ble.coordinator.BleTransport",
            side_effect=lambda device, **_k: built.pumps[device.address],
        ),
        patch("grundfos_ble.writes.CONFIRM_INTERVAL", 0.001),
        patch("grundfos_ble.writes.CONFIRM_TIMEOUT", 0.05),
    ):
        yield built


async def test_four_pumps_are_read_one_after_another(house: House) -> None:
    coordinators = await house.add(4)
    await house.advertise()
    assert [c.poll_count for c in coordinators] == [1, 1, 1, 1]
    assert all(c.connected for c in coordinators)
    assert house.most_at_once == 1


async def test_a_stuck_pump_does_not_stop_the_others(hass: HomeAssistant, house: House) -> None:
    coordinators = await house.add(4)
    stuck = house.pumps["AA:BB:CC:DD:00:00"]
    stuck.hangs = asyncio.Event()
    with patch.object(radio_module, "TURN_LIMIT", 0.05):
        for address in house.pumps:
            house.proxy.inject(address)
        await asyncio.sleep(0.5)
        assert all(c.connected for c in coordinators[1:])
        assert coordinators[0].data.measurements is None
        assert house.most_at_once == 2  # the stuck one and one other at a time
        stuck.hangs.set()
        await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinators[0].connected


async def test_a_change_waits_for_another_pumps_reading_and_then_goes_first(
    hass: HomeAssistant, house: House
) -> None:
    first, second, third = await house.add(3)
    await house.advertise()
    order: list[str] = []
    first_pump = house.pumps["AA:BB:CC:DD:00:00"]
    first_pump.hangs = asyncio.Event()
    reading = hass.async_create_task(first._async_poll())
    await _settle()
    queued = hass.async_create_task(third._async_poll())
    queued.add_done_callback(lambda _: order.append("reading"))
    await _settle()
    change = hass.async_create_task(
        second.async_write(
            "max_flow_limiter", lambda p: p.set_flow_limiter(maximum=True, enabled=True)
        )
    )
    change.add_done_callback(lambda _: order.append("change"))
    await _settle()
    house.most_at_once = 0
    first_pump.hangs.set()
    await asyncio.gather(reading, queued, change)
    assert order == ["change", "reading"]
    assert [ref for ref, _ in house.pumps["AA:BB:CC:DD:00:01"].sets] == [MAX_LIMITER]
    assert house.most_at_once <= 1
    assert not second._link.locked()


async def test_a_change_given_up_while_it_waits_for_its_turn_frees_everything(
    hass: HomeAssistant, house: House
) -> None:
    (coordinator,) = await house.add(1)
    await house.advertise()
    radio = async_get_radio(hass)
    async with radio.turn(READING, ANY):
        change = asyncio.ensure_future(
            coordinator.async_write("autonight", lambda p: p.set_autonight(True))
        )
        await _settle()
        assert not coordinator._link.locked()  # a waiting change keeps nothing from the pump
        change.cancel()
        await asyncio.wait({change})
        assert not coordinator._link.locked()
    await asyncio.wait_for(radio.acquire(READING, ANY), 1)
    assert house.pumps["AA:BB:CC:DD:00:00"].sets == []


@pytest.mark.parametrize("change_first", [True, False])
async def test_a_change_and_a_reading_of_one_pump_never_block_each_other(
    hass: HomeAssistant, house: House, change_first: bool
) -> None:
    """A change that goes first reads the pump, so the reading that waited isn't needed."""
    (coordinator,) = await house.add(1)
    await house.advertise()
    polls = coordinator.poll_count
    radio = async_get_radio(hass)
    turn = await radio.acquire(READING, ANY)
    reading = hass.async_create_task(coordinator._async_poll())
    await _settle()
    with patch.object(radio_module, "CHANGE_HEAD_START", 60.0 if change_first else -1.0):
        change = hass.async_create_task(
            coordinator.async_write("autonight", lambda p: p.set_autonight(True))
        )
        await _settle()
    radio.release(turn)
    async with asyncio.timeout(1):
        await asyncio.gather(reading, change)
    assert coordinator.last_write["outcome"] in ("applied", "unchanged")
    assert coordinator.poll_count == polls + (0 if change_first else 1)
    assert not coordinator._poll_put_off


async def test_two_changes_and_a_reading_of_one_pump_never_block_each_other(
    hass: HomeAssistant, house: House
) -> None:
    (coordinator,) = await house.add(1)
    await house.advertise()
    turn = await async_get_radio(hass).acquire(READING, ANY)
    tasks = [hass.async_create_task(coordinator._async_poll())]
    await _settle()
    for on in (True, False):
        tasks.append(
            hass.async_create_task(
                coordinator.async_write(f"autonight {on}", lambda p, on=on: p.set_autonight(on))
            )
        )
        await _settle()
    async_get_radio(hass).release(turn)
    async with asyncio.timeout(2):
        await asyncio.gather(*tasks)
    assert not coordinator._link.locked()


async def test_a_change_waits_for_the_first_reading_of_its_pump(
    hass: HomeAssistant, house: House
) -> None:
    """Both pumps just got power; nothing may be sent to one that hasn't been read yet."""
    (coordinator,) = await house.add(1)
    await house.advertise()
    coordinator.must_read = True
    turn = await async_get_radio(hass).acquire(READING, ANY)  # another pump's
    reading = hass.async_create_task(coordinator._async_poll())
    await _settle()
    change = hass.async_create_task(
        coordinator.async_write("autonight", lambda p: p.set_autonight(True))
    )
    await _settle()
    async_get_radio(hass).release(turn)
    async with asyncio.timeout(2):
        await asyncio.gather(reading, change)
    assert coordinator.last_write["outcome"] in ("applied", "unchanged")


async def test_a_reading_is_not_skipped_when_a_later_change_ended_unknown(
    hass: HomeAssistant, house: House
) -> None:
    """The first change read the pump, but the second one left it unread again."""
    (coordinator,) = await house.add(1)
    await house.advertise()
    pump = house.pumps["AA:BB:CC:DD:00:00"]
    turn = await async_get_radio(hass).acquire(READING, ANY)
    reading = hass.async_create_task(coordinator._async_poll())
    await _settle()
    good = hass.async_create_task(
        coordinator.async_write("autonight", lambda p: p.set_autonight(True))
    )
    await _settle()

    async def lost(_: Any) -> Any:
        pump.unreadable = True
        raise TimeoutError

    unknown = hass.async_create_task(coordinator.async_write("other", lost))
    unknown.add_done_callback(lambda _: setattr(pump, "unreadable", False))
    await _settle()
    async_get_radio(hass).release(turn)
    async with asyncio.timeout(2):
        await asyncio.gather(good, unknown, reading, return_exceptions=True)
    assert unknown.exception().translation_key == "unknown"
    assert not coordinator.must_read


async def test_a_change_behind_an_unknown_one_reads_first_if_a_reading_is_due(
    hass: HomeAssistant, house: House
) -> None:
    (coordinator,) = await house.add(1)
    await house.advertise()
    turn = await async_get_radio(hass).acquire(READING, ANY)
    reading = hass.async_create_task(coordinator._async_poll())
    await _settle()
    change = hass.async_create_task(
        coordinator.async_write("autonight", lambda p: p.set_autonight(True))
    )
    await _settle()
    coordinator.must_read = True  # what a change that ended unknown leaves behind
    async_get_radio(hass).release(turn)
    async with asyncio.timeout(2):
        await asyncio.gather(change, reading)
    assert coordinator.last_write["outcome"] in ("applied", "unchanged")


async def test_a_change_to_an_unread_pump_does_not_wait_for_a_pairing(
    hass: HomeAssistant, house: House
) -> None:
    (coordinator,) = await house.add(1)
    await house.advertise()
    coordinator.must_read = True
    with async_get_radio(hass).pairing(ANY):
        reading = hass.async_create_task(coordinator._async_poll())
        await _settle()
        async with asyncio.timeout(1):
            await coordinator.async_write("autonight", lambda p: p.set_autonight(True))
        assert not reading.done()
    await reading


async def test_unloading_while_a_change_reads_the_pump_first(
    hass: HomeAssistant, house: House
) -> None:
    (coordinator,) = await house.add(1)
    await house.advertise()
    pump = house.pumps["AA:BB:CC:DD:00:00"]
    coordinator.must_read = True
    turn = await async_get_radio(hass).acquire(READING, ANY)
    hass.async_create_task(coordinator._async_poll())
    await _settle()
    change = hass.async_create_task(
        coordinator.async_write("autonight", lambda p: p.set_autonight(True))
    )
    await _settle()
    pump.hangs = asyncio.Event()
    async_get_radio(hass).release(turn)
    await _settle()
    async with asyncio.timeout(2):
        await hass.config_entries.async_unload(house.entries[0].entry_id)
        await asyncio.wait({change})
    assert change.exception().translation_key == "not_running"
    assert not coordinator._link.locked()
    assert pump.sets == []


async def test_changes_to_a_stuck_pump_do_not_use_up_turns(
    hass: HomeAssistant, house: House
) -> None:
    first, second = await house.add(2)
    await house.advertise()
    pump = house.pumps["AA:BB:CC:DD:00:00"]
    pump.hangs = asyncio.Event()
    with patch.object(radio_module, "TURN_LIMIT", 0.2):
        stuck = hass.async_create_task(first._async_poll())
        await _settle()
        other = hass.async_create_task(second._async_poll())
        changes = [
            hass.async_create_task(first.async_write(name, lambda p: p.set_autonight(True)))
            for name in ("one", "two")
        ]
        async with asyncio.timeout(0.35):  # one limit, not three
            await other
        pump.hangs.set()
        await asyncio.gather(stuck, *changes)


async def test_a_change_keeps_its_place_while_its_own_pump_is_read(
    hass: HomeAssistant, house: House
) -> None:
    first, second = await house.add(2)
    await house.advertise()
    order: list[str] = []
    pump = house.pumps["AA:BB:CC:DD:00:00"]
    pump.hangs = asyncio.Event()
    own = hass.async_create_task(first._async_poll())
    await _settle()
    other = hass.async_create_task(second._async_poll())
    other.add_done_callback(lambda _: order.append("other reading"))
    await _settle()
    change = hass.async_create_task(first.async_write("autonight", lambda p: p.set_autonight(True)))
    change.add_done_callback(lambda _: order.append("change"))
    await _settle()
    pump.hangs.set()
    await asyncio.gather(own, other, change)
    assert order == ["change", "other reading"]


async def test_a_wait_in_which_the_proxy_heard_nothing_does_not_put_a_reading_off(
    hass: HomeAssistant, house: House
) -> None:
    """A proxy may not scan while it connects, and another pump's connection took 20 seconds."""
    (coordinator,) = await house.add(1)
    await house.advertise()
    polls = coordinator.poll_count
    module = "custom_components.grundfos_ble.coordinator"
    turn = await async_get_radio(hass).acquire(READING, ANY)
    reading = hass.async_create_task(coordinator._async_poll())
    await _settle()
    later = asyncio.get_running_loop().time() + POLL_ADVERT_MAX_AGE + 5
    with (
        patch(f"{module}.monotonic_time_coarse", return_value=later),
        patch(f"{module}.time", SimpleNamespace(monotonic=lambda: later)),
    ):
        async_get_radio(hass).release(turn)
        await reading
    assert coordinator.poll_count == polls + 1


@pytest.mark.parametrize("why", ["pairing", "button", "gone"])
async def test_a_reading_that_waited_is_put_off_when_things_changed(
    hass: HomeAssistant, house: House, why: str
) -> None:
    (coordinator,) = await house.add(1)
    await house.advertise()
    polls = coordinator.poll_count
    module = "custom_components.grundfos_ble.coordinator"
    clock = asyncio.get_running_loop().time()
    turn = await async_get_radio(hass).acquire(READING, ANY)
    reading = hass.async_create_task(coordinator._async_poll())
    await _settle()
    if why == "pairing":
        coordinator.pause_polling()
    elif why == "button":
        house.proxy.inject("AA:BB:CC:DD:00:00", service_data=SERVICE_DATA_BUTTON)
    later = clock + (ADVERT_STALE_SECONDS + 5 if why == "gone" else 0)
    with (
        patch(f"{module}.monotonic_time_coarse", return_value=later),
        patch(f"{module}.time", SimpleNamespace(monotonic=lambda: later)),
    ):
        async_get_radio(hass).release(turn)
        await reading
    assert coordinator.poll_count == polls
    assert coordinator.consecutive_failures == 0
    # Still due: the next chance is taken, not the next interval.
    coordinator.resume_polling()
    coordinator._pressed_at = None
    assert coordinator._needs_poll(coordinator._last_service_info, 1)
    await coordinator._async_poll()
    assert coordinator.poll_count == polls + 1
    assert not coordinator._needs_poll(coordinator._last_service_info, 1)


async def test_unloading_a_pump_that_waits_leaves_the_queue(
    hass: HomeAssistant, house: House
) -> None:
    coordinators = await house.add(2)
    radio = async_get_radio(hass)
    turn = await radio.acquire(READING, ANY)
    for address in house.pumps:
        house.proxy.inject(address)
    await _settle()
    assert await hass.config_entries.async_unload(house.entries[0].entry_id)
    radio.release(turn)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [c.poll_count for c in coordinators] == [0, 1]


async def test_pairing_starts_at_once_and_holds_other_pumps_readings_off(
    hass: HomeAssistant, house: House
) -> None:
    (coordinator,) = await house.add(1)
    await house.advertise()
    polls = coordinator.poll_count
    flow = GrundfosConfigFlow()
    flow.hass = hass
    pressed = asyncio.Event()

    async def wait_and_pair(_address: str) -> PairOutcome:
        await asyncio.wait_for(pressed.wait(), 5)
        return PairOutcome()

    async with async_get_radio(hass).turn(READING, ANY):  # another pump is being read
        with patch.object(flow, "_async_wait_and_pair", wait_and_pair):
            pairing = hass.async_create_task(flow._async_pair("AA:BB:CC:DD:00:09"))
            await _settle()
            assert async_get_radio(hass)._pairings
            reading = hass.async_create_task(coordinator._async_poll())
            await _settle()
    await _settle()
    assert not reading.done()
    pressed.set()
    await asyncio.gather(pairing, reading)
    assert coordinator.poll_count == polls + 1


async def test_the_reach_of_a_pump_is_what_can_connect_to_it(
    hass: HomeAssistant, proxy: FakeProxyScanner
) -> None:
    reach = reach_of(hass, PUMP_ADDRESS)
    assert reach() == frozenset()
    proxy.inject()
    assert reach() == {PROXY_SOURCE}
    passive = FakeProxyScanner("AA:BB:CC:00:00:99", "passive", None, False)
    unregister = bluetooth.async_register_scanner(hass, passive)
    passive.inject()
    assert reach() == {PROXY_SOURCE}
    unregister()


async def test_converting_a_pump_takes_a_turn(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=PUMP_ADDRESS, data=ENTRY_DATA)
    flow = NowSupportedFlow(entry)
    flow.hass = hass
    with patch.object(flow, "_async_read", return_value=None) as read:
        async with async_get_radio(hass).turn(READING, ANY):
            converting = hass.async_create_task(flow.async_step_confirm({}))
            await _settle()
            read.assert_not_called()
        await converting
    read.assert_called_once()


def test_one_queue_for_all(hass: HomeAssistant) -> None:
    assert async_get_radio(hass) is async_get_radio(hass)
