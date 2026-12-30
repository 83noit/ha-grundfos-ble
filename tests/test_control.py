"""Changing the pump: what the options allow, how a change shares the link, how it can end."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grundfos_ble.config_flow import GrundfosConfigFlow
from custom_components.grundfos_ble.const import (
    CONF_CAPABILITIES,
    CONF_FAMILY,
    CONF_TYPE,
    DOMAIN,
    ISSUE_STOPPED,
    LINK_TIMEOUT,
    OPT_ALLOW_AUTONIGHT,
    OPT_ALLOW_CONTROL,
    OPT_ALLOW_FLOW_LIMITERS,
    OPT_ALLOW_STOP,
    OPT_MINIMUMS,
    OPT_MODES,
    OPT_SCAN_INTERVAL,
    POLL_TIMEOUT,
    READ_BACK_TIMEOUT,
    WRITE_TIMEOUT,
)
from custom_components.grundfos_ble.control import holds_write, permissions_from
from custom_components.grundfos_ble.diagnostics import async_get_config_entry_diagnostics
from grundfos_ble import (
    ALPHA2_GO,
    ALPHA3,
    ALPHA_HWR,
    Command,
    ConnectionLost,
    ControlMode,
    GrundfosConnectionError,
    RequestTimeout,
    WritePermissions,
)
from grundfos_ble.genibus.classic import command
from grundfos_ble.genibus.objects import ObjectRef, get_request, set_request
from grundfos_ble.genibus.telegram import Telegram
from grundfos_ble.testing import SimulatedPump, load_fixture

from .conftest import (
    ALL_CAPABILITIES,
    ENTRY_DATA,
    LIB_FIXTURES,
    PROXY_SOURCE,
    PUMP_ADDRESS,
    PUMP_NAME,
    SERVICE_DATA_BUTTON,
    FakeProxyScanner,
)

ALPHA3_RECORDING = LIB_FIXTURES.parent / "alpha3" / "captured-2026-12-19.hex"
ALLOWED: dict[str, Any] = {
    OPT_SCAN_INTERVAL: 60,
    OPT_ALLOW_CONTROL: True,
    OPT_MODES: ["constant_curve", "cp_autoadapt"],
    OPT_MINIMUMS: {"constant_curve": 2500.0},
    OPT_ALLOW_FLOW_LIMITERS: True,
    OPT_ALLOW_AUTONIGHT: True,
    OPT_ALLOW_STOP: True,
}
CONTROLS = {
    "switch.test_pump_autonight",
    "switch.test_pump_maximum_flow_limiter",
    "switch.test_pump_minimum_flow_limiter",
    "number.test_pump_maximum_flow_limit",
    "number.test_pump_minimum_flow_limit",
    "binary_sensor.test_pump_flow_limiter_active",
    "select.test_pump_control_mode",
    "number.test_pump_constant_curve_setpoint",
    "button.test_pump_start",
    "button.test_pump_stop",
}
MAX_LIMITER, NIGHT, RUNNING = "86/600", "90/8", "86/8"


class Pump(SimulatedPump):
    """The library's simulated pump, reached through the fake proxy."""

    last_source: str | None = PROXY_SOURCE
    hold: asyncio.Event | None = None
    """While set and not fired, every request waits for it."""
    waiting: asyncio.Event | None = None
    silent: frozenset[str] = frozenset()
    """Objects that get no answer, which closes the link."""

    drops: int = 0
    """How many links are still to be lost ..."""
    drops_at: int = 0
    """... each at its request of this number (0 is the first)."""
    _asked: int = 0

    async def connect(self) -> None:
        self._asked = 0
        await super().connect()

    def _get(self, ref: str) -> bytes:
        if ref in self.silent:
            self.connected = False
            raise RequestTimeout("no reply")
        return super()._get(ref)

    async def request(self, telegram: Telegram, **kwargs: Any) -> Telegram:
        if self.hold is not None and self.waiting is not None:
            self.waiting.set()
            await self.hold.wait()
        self._asked += 1
        if self.drops and self._asked > self.drops_at:
            self.drops -= 1
            self.connected = False
            raise ConnectionLost("dropped")
        return await super().request(telegram, **kwargs)

    def pause(self) -> None:
        self.hold, self.waiting = asyncio.Event(), asyncio.Event()


@pytest.fixture
def pump() -> Generator[Pump]:
    """One simulated ALPHA2 GO behind every connection the coordinator makes."""
    simulated = Pump.alpha2go()
    assert isinstance(simulated, Pump)
    simulated.connected = False
    with (
        patch(
            "custom_components.grundfos_ble.coordinator.BleTransport",
            side_effect=lambda *_a, **_k: simulated,
        ),
        patch("grundfos_ble.writes.CONFIRM_INTERVAL", 0.001),
        patch("grundfos_ble.writes.CONFIRM_TIMEOUT", 0.05),
    ):
        yield simulated


def _entry(options: dict[str, Any], **data: Any) -> MockConfigEntry:
    known = {CONF_FAMILY: 52, CONF_TYPE: 6, CONF_CAPABILITIES: ALL_CAPABILITIES}
    return MockConfigEntry(
        domain=DOMAIN,
        title=PUMP_NAME,
        unique_id=PUMP_ADDRESS,
        data={k: v for k, v in {**ENTRY_DATA, **known, **data}.items() if v is not None},
        options=options,
    )


async def _load(hass: HomeAssistant, entry: MockConfigEntry, proxy: FakeProxyScanner) -> Any:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    proxy.inject()
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry.runtime_data


async def _switch(hass: HomeAssistant, name: str, on: bool) -> None:
    await hass.services.async_call(
        "switch",
        "turn_on" if on else "turn_off",
        {"entity_id": f"switch.test_pump_{name}"},
        blocking=True,
    )


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state.state


def _registered(hass: HomeAssistant, entry: MockConfigEntry) -> set[str]:
    return {
        e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }


# --- What the options allow ---


async def test_an_upgraded_entry_gets_no_controls_and_sends_nothing(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry({OPT_SCAN_INTERVAL: 60})
    coordinator = await _load(hass, entry, proxy)
    registered = _registered(hass, entry)
    assert not registered & CONTROLS
    assert {e.split(".")[0] for e in registered} == {"sensor", "binary_sensor"}
    assert coordinator.permissions == WritePermissions()
    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write("autonight", lambda p: p.set_autonight(True))
    assert err.value.translation_key == "control_off"
    assert pump.sets == []


async def test_loading_with_everything_allowed_sends_nothing(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(ALLOWED)
    await _load(hass, entry, proxy)
    assert _registered(hass, entry) >= CONTROLS
    assert pump.sets == []


@pytest.mark.parametrize(
    ("option", "missing"),
    [
        (OPT_ALLOW_AUTONIGHT, {"switch.test_pump_autonight"}),
        (
            OPT_ALLOW_FLOW_LIMITERS,
            {e for e in CONTROLS if "maximum" in e or "minimum" in e},
        ),
        (OPT_ALLOW_STOP, {"button.test_pump_stop"}),
        (OPT_ALLOW_CONTROL, CONTROLS),
    ],
)
async def test_turning_an_option_off_removes_its_controls(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump, option: str, missing: set[str]
) -> None:
    entry = _entry(ALLOWED)
    await _load(hass, entry, proxy)
    hass.config_entries.async_update_entry(entry, options={**ALLOWED, option: False})
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert _registered(hass, entry) & CONTROLS == CONTROLS - missing


async def test_an_entry_that_does_not_say_which_pump_it_is_gets_no_controls(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    """Entries paired before 0.5.0b3 are read as an ALPHA2 GO, but may be an ALPHA HWR."""
    entry = _entry(ALLOWED, family=None, type=None)
    coordinator = await _load(hass, entry, proxy)
    assert not _registered(hass, entry) & CONTROLS
    assert coordinator.permissions == WritePermissions()


def test_permissions_use_wire_units_and_leave_out_what_is_not_chosen() -> None:
    options = {
        OPT_ALLOW_CONTROL: True,
        OPT_MODES: ["constant_pressure", "constant_flow", "constant_curve", "pp_autoadapt"],
        OPT_MINIMUMS: {"constant_pressure": 2.0, "constant_flow": 1.8},
    }
    permissions = permissions_from(options, ALPHA2_GO)
    # Constant curve has no minimum, so it isn't offered.
    assert permissions.modes == {
        ControlMode.CONSTANT_PRESSURE: 19608.0,
        ControlMode.CONSTANT_FLOW: pytest.approx(0.0005),
        ControlMode.PP_AUTOADAPT: None,
    }
    assert not permissions.flow_limiters
    assert not permissions.autonight
    assert permissions.start  # comes with control
    assert not permissions.stop


def test_a_pump_the_library_does_not_write_to_gets_no_permissions() -> None:
    assert permissions_from(ALLOWED, ALPHA_HWR) == WritePermissions()


# --- An ALPHA3 ---


@pytest.fixture
def alpha3(pump: Pump) -> Pump:
    """An ALPHA3 25-40 180, from its recording, in place of the ALPHA2 GO."""
    recorded = SimulatedPump.from_exchanges(load_fixture(ALPHA3_RECORDING))
    pump.objects, pump.type = recorded.objects, 1
    return pump


ALPHA3_DATA: dict[str, Any] = {
    CONF_TYPE: 1,
    CONF_CAPABILITIES: ["alarms", "autonight", "energy", "operation", "statistics", "warnings"],
}


async def test_an_alpha3_gets_the_controls_it_has(
    hass: HomeAssistant, proxy: FakeProxyScanner, alpha3: Pump
) -> None:
    entry = _entry(ALLOWED, **ALPHA3_DATA)
    coordinator = await _load(hass, entry, proxy)
    assert coordinator.profile is ALPHA3
    assert _registered(hass, entry) & CONTROLS == {
        "switch.test_pump_autonight",
        "select.test_pump_control_mode",
        "number.test_pump_constant_curve_setpoint",
        "button.test_pump_start",
        "button.test_pump_stop",
    }
    assert alpha3.sets == []
    await _switch(hass, "autonight", not alpha3.data(NIGHT)[0])
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.test_pump_control_mode", "option": "constant_curve"},
        blocking=True,
    )
    assert _state(hass, "select.test_pump_control_mode") == "constant_curve"
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.test_pump_constant_curve_setpoint", "value": 2600},
        blocking=True,
    )
    assert float(_state(hass, "number.test_pump_constant_curve_setpoint")) == 2600
    assert [ref for ref, _ in alpha3.sets] == [NIGHT, "86/10", "86/14"]


async def test_an_alpha3_is_stopped_and_started(
    hass: HomeAssistant, proxy: FakeProxyScanner, alpha3: Pump
) -> None:
    await _load(hass, _entry(ALLOWED, **ALPHA3_DATA), proxy)
    assert _state(hass, "button.test_pump_start") == "unavailable"
    for name, other in (("stop", "start"), ("start", "stop")):
        await hass.services.async_call(
            "button", "press", {"entity_id": f"button.test_pump_{name}"}, blocking=True
        )
        assert _state(hass, f"button.test_pump_{name}") == "unavailable"
        assert _state(hass, f"button.test_pump_{other}") != "unavailable"
    assert [ref for ref, _ in alpha3.sets] == ["STOP", "START"]


async def test_start_is_there_when_a_pump_that_says_it_runs_stands_still(
    hass: HomeAssistant, proxy: FakeProxyScanner, alpha3: Pump
) -> None:
    alpha3.seized = alpha3._stopped_once = True  # at rest, and says it runs
    await _load(hass, _entry(ALLOWED, **ALPHA3_DATA), proxy)
    assert _state(hass, "sensor.test_pump_speed") == "0.0"
    assert alpha3.data(RUNNING)[1] == 0
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.test_pump_start"}, blocking=True
    )
    assert [ref for ref, _ in alpha3.sets] == ["START"]


# --- A change that works ---


async def test_a_switch_sends_once_and_shows_what_the_pump_reports(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    polls = coordinator.poll_count
    assert _state(hass, "switch.test_pump_maximum_flow_limiter") == "off"
    assert _state(hass, "binary_sensor.test_pump_flow_limiter_active") == "off"
    await _switch(hass, "maximum_flow_limiter", True)
    assert [ref for ref, _ in pump.sets] == [MAX_LIMITER]
    # Read back at once, without waiting for a poll.
    assert coordinator.poll_count == polls
    assert _state(hass, "switch.test_pump_maximum_flow_limiter") == "on"
    assert _state(hass, "binary_sensor.test_pump_flow_limiter_active") == "on"
    assert not pump.connected
    assert coordinator.last_write["outcome"] == "applied"


async def test_a_limit_keeps_the_limiter_on_or_off(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    await _load(hass, _entry(ALLOWED), proxy)
    number = hass.states.get("number.test_pump_maximum_flow_limit")
    assert number is not None
    assert (number.attributes["min"], number.attributes["max"]) == (1.5, 3.5)
    data = pump.data(MAX_LIMITER)
    pump.put(MAX_LIMITER, data[:1] + b"\x01" + data[2:])  # switched on elsewhere since the poll
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.test_pump_maximum_flow_limit", "value": 2.5},
        blocking=True,
    )
    assert float(_state(hass, "number.test_pump_maximum_flow_limit")) == 2.5
    assert _state(hass, "switch.test_pump_maximum_flow_limiter") == "on"


async def test_an_adjusted_value_shows_as_the_pump_holds_it(
    hass: HomeAssistant,
    proxy: FakeProxyScanner,
    pump: Pump,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _load(hass, _entry(ALLOWED), proxy)
    clamped = bytes.fromhex("3a11a2b4")  # 0.000555555 m³/s = 2.0 m³/h
    pump.alter[MAX_LIMITER] = lambda d: d[:2] + clamped + d[6:]
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.test_pump_maximum_flow_limit", "value": 3.0},
        blocking=True,
    )
    assert float(_state(hass, "number.test_pump_maximum_flow_limit")) == pytest.approx(
        2.0, abs=0.01
    )


# --- A change that doesn't ---


async def test_a_refused_change_sends_nothing_and_says_why(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    running = pump.data(RUNNING)
    pump.put(RUNNING, running[:1] + b"\x01" + running[2:])  # stopped at its panel meanwhile
    with pytest.raises(ServiceValidationError) as err:
        await _switch(hass, "autonight", not bool(pump.data(NIGHT)[0]))
    assert err.value.translation_key == "refused_stopped"
    assert pump.sets == []
    assert not coordinator.must_read
    # The refusal's own reading already shows the stop.
    assert ir.async_get(hass).async_get_issue(
        DOMAIN, f"{ISSUE_STOPPED}_{coordinator.entry.entry_id}"
    )


async def test_a_permission_the_owner_did_not_give_is_refused_by_the_library(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    options = {**ALLOWED, OPT_ALLOW_AUTONIGHT: False, OPT_ALLOW_STOP: False}
    coordinator = await _load(hass, _entry(options), proxy)
    for change in (
        lambda p: p.set_autonight(True),
        lambda p: p.stop(),
        lambda p: p.set_control_mode(ControlMode.CONSTANT_PRESSURE),
        lambda p: p.set_setpoint(ControlMode.CONSTANT_CURVE, 2000.0),
    ):
        with pytest.raises(ServiceValidationError):
            await coordinator.async_write("test", change)
    assert pump.sets == []


async def test_a_rejected_change_is_an_error_and_changes_nothing(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    await _load(hass, _entry(ALLOWED), proxy)
    pump.refuse[MAX_LIMITER] = 4
    with pytest.raises(HomeAssistantError) as err:
        await _switch(hass, "maximum_flow_limiter", True)
    assert err.value.translation_key == "rejected"
    assert _state(hass, "switch.test_pump_maximum_flow_limiter") == "off"


async def test_a_lost_acknowledgement_is_settled_by_reading_not_by_sending_again(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    pump.lose_reply.add(MAX_LIMITER)
    await _switch(hass, "maximum_flow_limiter", True)
    assert [ref for ref, _ in pump.sets] == [MAX_LIMITER]
    assert coordinator.last_write["outcome"] == "applied"
    assert _state(hass, "switch.test_pump_maximum_flow_limiter") == "on"


async def test_after_an_unknown_result_only_reads_are_sent_until_one_succeeds(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    pump.lose_reply.add(MAX_LIMITER)

    async def change(p: Any) -> Any:
        pump.unreachable = True  # the link can't come back after the lost reply
        return await p.set_flow_limiter(maximum=True, enabled=True)

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write("max_flow_limiter", change)
    assert err.value.translation_key == "unknown"
    assert coordinator.must_read
    assert _state(hass, "switch.test_pump_maximum_flow_limiter") == "unknown"
    assert _state(hass, "number.test_pump_maximum_flow_limit") == "unknown"
    with pytest.raises(HomeAssistantError) as err:
        await _switch(hass, "maximum_flow_limiter", False)
    assert err.value.translation_key == "must_read"
    assert len(pump.sets) == 1

    pump.unreachable = False
    await coordinator._async_poll()
    assert _state(hass, "switch.test_pump_maximum_flow_limiter") == "on"
    await _switch(hass, "maximum_flow_limiter", False)
    assert len(pump.sets) == 2


async def test_an_unexpected_error_after_sending_counts_as_unknown(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)

    async def change(p: Any) -> Any:
        await p.set_autonight(not bool(pump.data(NIGHT)[0]))
        pump.unreachable = True
        await p.transport.disconnect()
        raise TimeoutError

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write("autonight", change)
    assert err.value.translation_key == "unknown"
    assert coordinator.must_read


async def test_a_pump_that_cannot_be_reached_is_reported_as_unchanged(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    pump.unreachable = True
    with pytest.raises(HomeAssistantError) as err:
        await _switch(hass, "maximum_flow_limiter", True)
    assert err.value.translation_key == "not_sent"
    assert pump.sets == []
    assert not coordinator.must_read


async def test_another_pump_answering_is_never_written_to(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    await _load(hass, _entry(ALLOWED), proxy)
    pump.type = 7
    with pytest.raises(HomeAssistantError) as err:
        await _switch(hass, "maximum_flow_limiter", True)
    assert err.value.translation_key == "other_pump"
    assert pump.sets == []


@pytest.mark.parametrize(
    ("spoil", "key"),
    [
        (lambda c: setattr(c, "advertising", False), "out_of_reach"),
        (lambda c: c.pause_polling(), "pairing"),
        (lambda c: c._async_forget_data(), "must_read"),
    ],
)
async def test_nothing_is_sent_while_the_pump_is_not_ready(
    hass: HomeAssistant,
    proxy: FakeProxyScanner,
    pump: Pump,
    spoil: Callable[[Any], None],
    key: str,
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    spoil(coordinator)
    connects = pump.connects
    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write("autonight", lambda p: p.set_autonight(True))
    assert err.value.translation_key == key
    assert pump.connects == connects


# --- Sharing the link ---


async def test_a_change_waits_for_a_running_poll(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    pump.pause()
    assert pump.hold is not None
    assert pump.waiting is not None
    poll = hass.async_create_task(coordinator._async_poll())
    await pump.waiting.wait()
    connects = pump.connects
    change = hass.async_create_task(_switch(hass, "maximum_flow_limiter", True))
    for _ in range(10):
        await asyncio.sleep(0)
    assert pump.connects == connects
    assert pump.sets == []
    pump.hold.set()
    await poll
    await change
    assert [ref for ref, _ in pump.sets] == [MAX_LIMITER]
    assert not coordinator._link.locked()


async def test_only_the_newest_waiting_request_for_a_control_is_sent(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)

    def limit(value: float) -> Any:
        return coordinator.async_write(
            "max_flow_limit",
            lambda p: p.set_flow_limiter(maximum=True, enabled=False, limit_m3h=value),
        )

    async with coordinator._linked():
        tasks = [asyncio.ensure_future(limit(value)) for value in (1.6, 1.7, 1.8)]
        await asyncio.sleep(0)
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert [getattr(r, "translation_key", None) for r in results] == ["replaced", "replaced", None]
    assert len(pump.sets) == 1
    assert float(_state(hass, "number.test_pump_maximum_flow_limit")) == 1.8


async def test_a_request_given_up_while_waiting_is_never_sent(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    async with coordinator._linked():
        task = asyncio.ensure_future(
            coordinator.async_write("autonight", lambda p: p.set_autonight(True))
        )
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.wait({task})
    await hass.async_block_till_done()
    assert pump.sets == []
    assert not coordinator._link.locked()


@pytest.mark.parametrize("unload", [False, True])
async def test_a_started_change_runs_to_its_end(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump, unload: bool
) -> None:
    """An automation that restarts, or an entry that unloads, can't cut it short."""
    entry = _entry(ALLOWED)
    coordinator = await _load(hass, entry, proxy)
    pump.pause()
    assert pump.hold is not None
    assert pump.waiting is not None
    change = asyncio.ensure_future(_switch(hass, "maximum_flow_limiter", True))
    await pump.waiting.wait()
    if unload:
        ending = asyncio.ensure_future(hass.config_entries.async_unload(entry.entry_id))
        await asyncio.sleep(0.01)
        assert not ending.done()
    else:
        change.cancel()
        await asyncio.wait({change})
    pump.hold.set()
    if unload:
        assert await ending
        await asyncio.wait({change})
    await hass.async_block_till_done()
    assert [ref for ref, _ in pump.sets] == [MAX_LIMITER]
    assert coordinator.last_write["outcome"] == "applied"
    assert not pump.connected
    assert not coordinator._link.locked()


async def test_a_change_waiting_when_the_entry_unloads_is_dropped(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(ALLOWED)
    coordinator = await _load(hass, entry, proxy)
    async with coordinator._linked():
        waiting = asyncio.ensure_future(
            coordinator.async_write("autonight", lambda p: p.set_autonight(True))
        )
        await asyncio.sleep(0)
        assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError) as err:
        await waiting
    assert err.value.translation_key == "not_running"
    assert pump.sets == []


# --- The stopped pump ---


async def test_the_stopped_notice_lasts_until_a_reading_shows_the_pump_running(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    running = pump.data(RUNNING)
    pump.put(RUNNING, running[:1] + b"\x01" + running[2:])
    entry = _entry(ALLOWED)
    coordinator = await _load(hass, entry, proxy)

    def notice() -> ir.IssueEntry | None:
        return ir.async_get(hass).async_get_issue(DOMAIN, f"{ISSUE_STOPPED}_{entry.entry_id}")

    found = notice()
    assert found is not None
    assert found.is_persistent
    coordinator._async_forget_data()  # its power is cut
    assert notice() is not None
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert notice() is not None
    pump.put(RUNNING, running)
    await entry.runtime_data._async_poll_pump(coordinator._last_service_info)
    assert notice() is None


async def test_no_stopped_notice_without_control(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    running = pump.data(RUNNING)
    pump.put(RUNNING, running[:1] + b"\x01" + running[2:])
    entry = _entry({})
    await _load(hass, entry, proxy)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"{ISSUE_STOPPED}_{entry.entry_id}") is None


# --- The options form ---


async def _turn_on(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {OPT_SCAN_INTERVAL: 60, OPT_ALLOW_CONTROL: True}
    )


async def test_turning_control_on_asks_for_modes_and_their_minimums(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry({}, family=None, type=None)  # paired before 0.5.0b3
    await _load(hass, entry, proxy)
    result = await _turn_on(hass, entry)
    assert result["step_id"] == "control"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            OPT_MODES: ["constant_curve", "cp_autoadapt"],
            OPT_ALLOW_FLOW_LIMITERS: True,
            OPT_ALLOW_AUTONIGHT: False,
        },
    )
    assert result["step_id"] == "minimums"
    (field,) = result["data_schema"].schema  # AUTOADAPT has no setpoint to ask about
    assert field == "constant_curve"
    assert not callable(field.default)  # nothing is suggested
    config = result["data_schema"].schema[field].config
    assert (config["min"], config["max"]) == (1650, 5837)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"constant_curve": 2500}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (entry.data[CONF_FAMILY], entry.data[CONF_TYPE]) == (52, 6)
    assert entry.runtime_data.permissions.modes == {
        ControlMode.CONSTANT_CURVE: 2500,
        ControlMode.CP_AUTOADAPT: None,
    }
    assert "switch.test_pump_maximum_flow_limiter" in _registered(hass, entry)
    assert "switch.test_pump_autonight" not in _registered(hass, entry)
    assert pump.sets == []


async def test_turning_control_off_needs_no_pump_and_forgets_the_rest(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(ALLOWED)
    await _load(hass, entry, proxy)
    pump.unreachable = True
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {OPT_SCAN_INTERVAL: 60, OPT_ALLOW_CONTROL: False}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.options == {OPT_SCAN_INTERVAL: 60}
    assert not _registered(hass, entry) & CONTROLS


async def test_control_cannot_be_turned_on_without_reading_the_pump(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry({})
    await _load(hass, entry, proxy)
    pump.unreachable = True
    result = await _turn_on(hass, entry)
    assert result["errors"] == {"base": "cannot_read_pump"}
    pump.unreachable = False
    pump.type = 7
    result = await _turn_on(hass, entry)
    assert result["errors"] == {"base": "other_pump"}
    assert entry.options == {}


async def test_an_old_entry_that_turns_out_to_be_an_alpha_hwr_stays_read_only(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry({}, family=None, type=None)
    await _load(hass, entry, proxy)
    pump.type = 7
    result = await _turn_on(hass, entry)
    assert result["errors"] == {"base": "control_not_supported"}
    assert entry.data[CONF_TYPE] == 7
    # Now that it is known, the form no longer offers control.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert list(result["data_schema"].schema) == [OPT_SCAN_INTERVAL]


async def test_diagnostics_show_the_permissions_and_the_last_change(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    options = {
        **ALLOWED,
        OPT_MODES: ["constant_pressure", *ALLOWED[OPT_MODES]],
        OPT_MINIMUMS: {"constant_pressure": 2.9, "constant_curve": 2500.0},
    }
    entry = _entry(options)
    coordinator = await _load(hass, entry, proxy)
    pump.unreachable = True
    with pytest.raises(HomeAssistantError):
        await coordinator.async_write("autonight", lambda p: p.set_autonight(True))
    control = (await async_get_config_entry_diagnostics(hass, entry))["control"]
    assert control["allowed"] is True
    assert control["minimums"] == {
        "constant_pressure": "2.9 m",
        "constant_curve": "2500 rpm",
        "cp_autoadapt": None,
    }
    assert dt_util.parse_datetime(control["last_write"]["at"]) is not None
    assert control["last_write"]["outcome"] == "not sent"


async def test_a_link_lost_before_sending_changes_nothing(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)

    async def change(p: Any) -> Any:
        raise ConnectionLost("dropped")

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write("autonight", change)
    assert err.value.translation_key == "not_sent"
    assert not coordinator.must_read


@pytest.mark.parametrize("drops_at", [0, 1, 2])
async def test_a_link_lost_before_sending_is_tried_once_more(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump, drops_at: int
) -> None:
    """Lost while asking which pump it is (0), or in the checks that come before the change."""
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    connects = pump.connects
    pump.drops, pump.drops_at = 1, drops_at
    await _switch(hass, "maximum_flow_limiter", True)
    assert [ref for ref, _ in pump.sets] == [MAX_LIMITER]
    assert pump.connects == connects + 2
    assert coordinator.last_write["outcome"] == "applied"
    assert _state(hass, "switch.test_pump_maximum_flow_limiter") == "on"
    assert not pump.connected


async def test_a_link_lost_before_sending_twice_is_not_tried_again(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    connects = pump.connects
    pump.drops = 5
    with pytest.raises(HomeAssistantError) as err:
        await _switch(hass, "maximum_flow_limiter", True)
    assert err.value.translation_key == "not_sent"
    assert pump.connects == connects + 2
    assert pump.sets == []
    assert not coordinator.must_read


@pytest.mark.parametrize("why", ["pairing", "button", "gone"])
async def test_no_second_try_when_it_would_be_in_the_way(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump, why: str
) -> None:
    """Someone started pairing, or the pump lost power, while the first try was failing."""
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    connects = pump.connects

    async def change(_: Any) -> Any:
        if why == "pairing":
            coordinator.pause_polling()
        elif why == "button":
            proxy.inject(service_data=SERVICE_DATA_BUTTON)
        else:
            coordinator.advertising = False
        raise ConnectionLost("dropped")

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write("autonight", change)
    assert err.value.translation_key == "not_sent"
    assert pump.connects == connects + 1


async def test_a_pump_that_cannot_be_reached_is_not_tried_again(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    """The transport has made its own attempts by then."""
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    connect = AsyncMock(side_effect=GrundfosConnectionError("no slot"))
    with patch.object(pump, "connect", connect), pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write("autonight", lambda p: p.set_autonight(True))
    assert err.value.translation_key == "not_sent"
    connect.assert_awaited_once()


async def test_the_second_try_makes_every_check_again(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    running = pump.data(RUNNING)

    async def change(p: Any) -> Any:
        if pump.data(RUNNING) == running:
            pump.put(RUNNING, running[:1] + b"\x01" + running[2:])  # stopped between the tries
            pump.connected = False
        return await p.set_flow_limiter(maximum=True, enabled=True)

    with pytest.raises(ServiceValidationError) as err:
        await coordinator.async_write("max_flow_limiter", change)
    assert err.value.translation_key == "refused_stopped"
    assert pump.sets == []


@pytest.mark.parametrize(
    "lost", [lambda p: p.lose_reply.add(MAX_LIMITER), lambda p: p.lose_request.add(MAX_LIMITER)]
)
async def test_a_change_that_may_have_arrived_is_never_sent_again(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump, lost: Callable[[Pump], None]
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    lost(pump)
    tries = 0

    async def change(p: Any) -> Any:
        nonlocal tries
        tries += 1
        pump.log.clear()
        pump.unreachable = True
        return await p.set_flow_limiter(maximum=True, enabled=True)

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write("max_flow_limiter", change)
    assert err.value.translation_key == "unknown"
    assert tries == 1
    assert pump.log.count(f"SET {MAX_LIMITER}") == 1
    assert coordinator.must_read


SET_FRAME = Telegram.request(set_request(ObjectRef(90, 8), 1, 1, b"\x01")).encode()
GET_FRAME = Telegram.request(get_request(ObjectRef(90, 8))).encode()


@pytest.mark.parametrize(
    ("frames", "key"),
    [
        (deque([("tx", GET_FRAME), ("tx", SET_FRAME)]), "unknown"),
        (deque([("tx", GET_FRAME)] * 4, maxlen=4), "not_sent"),  # an older one may be missing
    ],
)
async def test_the_frames_are_believed_over_the_exception(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump, frames: Any, key: str
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    tries = 0

    async def change(p: Any) -> Any:
        nonlocal tries
        tries += 1
        pump.last_frames = frames
        raise ConnectionLost("dropped")

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write("autonight", change)
    assert err.value.translation_key == key
    assert tries == 1


def test_only_questions_count_as_nothing_written() -> None:
    stop = Telegram.request(command(Command.STOP)).encode()
    assert not holds_write([("tx", GET_FRAME), ("rx", SET_FRAME)])
    assert not holds_write([])
    assert holds_write([("tx", GET_FRAME), ("tx", SET_FRAME)])
    assert holds_write([("tx", stop)])
    assert holds_write([("tx", b"\x27\x00")])  # unreadable: can't be sure


# --- Several changes in a row, and readings that fall short ---


async def test_a_change_asked_for_during_another_waits_its_turn(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    asked = asyncio.Event()
    go_on = asyncio.Event()

    async def slow(p: Any) -> Any:
        result = await p.set_autonight(True)
        asked.set()
        await go_on.wait()
        return result

    first = asyncio.ensure_future(coordinator.async_write("autonight", slow))
    await asked.wait()
    coordinator.async_update_listeners()
    # Still the last reading, not unknown and not what was asked for.
    assert _state(hass, "switch.test_pump_autonight") == "off"
    second = asyncio.ensure_future(_switch(hass, "maximum_flow_limiter", True))
    await asyncio.sleep(0.01)
    assert not second.done()
    go_on.set()
    await first
    await second
    assert [ref for ref, _ in pump.sets] == [NIGHT, MAX_LIMITER]


async def test_a_change_waiting_behind_an_unconfirmed_one_is_not_sent(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry(ALLOWED), proxy)
    asked = asyncio.Event()
    go_on = asyncio.Event()

    async def cut_off(p: Any) -> Any:
        asked.set()
        await go_on.wait()
        await p.transport.disconnect()
        pump.unreachable = True
        raise TimeoutError

    first = asyncio.ensure_future(coordinator.async_write("autonight", cut_off))
    await asked.wait()
    second = asyncio.ensure_future(_switch(hass, "maximum_flow_limiter", True))
    await asyncio.sleep(0.01)
    go_on.set()
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert [getattr(r, "translation_key", None) for r in results] == ["unknown", "must_read"]
    assert pump.sets == []


async def test_a_read_back_without_the_operation_state_polls_again_at_once(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    coordinator = await _load(hass, _entry({**ALLOWED, OPT_SCAN_INTERVAL: 600}), proxy)

    async def change(p: Any) -> Any:
        result = await p.set_autonight(True)
        pump.silent = frozenset({RUNNING})
        return result

    await coordinator.async_write("autonight", change)
    assert coordinator.must_read
    assert coordinator._last_poll is None
    pump.silent = frozenset()
    await coordinator._async_poll()  # not skipped for having been silent
    assert not coordinator.must_read
    await _switch(hass, "maximum_flow_limiter", True)


async def test_a_silent_range_costs_neither_the_others_nor_every_poll(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    pump.silent = frozenset({"86/13"})  # constant curve's limits
    options = {
        **ALLOWED,
        OPT_MODES: ["constant_pressure", "constant_curve", "constant_flow"],
        OPT_MINIMUMS: {"constant_pressure": 3.0, "constant_curve": 2500.0, "constant_flow": 1.0},
    }
    coordinator = await _load(hass, _entry(options), proxy)
    assert set(coordinator.setpoint_ranges) == {ControlMode.CONSTANT_PRESSURE}
    await coordinator._async_poll()  # skips the silent one
    assert set(coordinator.setpoint_ranges) == {
        ControlMode.CONSTANT_PRESSURE,
        ControlMode.CONSTANT_FLOW,
    }
    assert set(coordinator.limiter_ranges) == {"max", "min"}
    pump.silent = frozenset()
    await coordinator._async_poll()
    await coordinator._async_poll()
    assert ControlMode.CONSTANT_CURVE in coordinator.setpoint_ranges


# --- A pump whose operation state could not be read at pairing ---

NO_OPERATION = [c for c in ALL_CAPABILITIES if c != "operation"]


async def test_without_the_operation_state_there_is_no_control(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(ALLOWED, **{CONF_CAPABILITIES: NO_OPERATION})
    coordinator = await _load(hass, entry, proxy)
    assert not _registered(hass, entry) & CONTROLS
    assert not coordinator.control_allowed


async def test_turning_control_on_asks_for_the_operation_state_again(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry({}, **{CONF_CAPABILITIES: NO_OPERATION})
    await _load(hass, entry, proxy)
    pump.silent = frozenset({RUNNING})
    assert (await _turn_on(hass, entry))["errors"] == {"base": "cannot_read_pump"}
    assert "operation" not in entry.data[CONF_CAPABILITIES]
    pump.silent = frozenset()
    assert (await _turn_on(hass, entry))["step_id"] == "control"
    assert "operation" in entry.data[CONF_CAPABILITIES]


async def test_pairing_reports_a_link_that_stays_busy(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(ALLOWED)
    coordinator = await _load(hass, entry, proxy)
    flow = GrundfosConfigFlow()
    flow.hass = hass
    flow._entry = entry
    with patch("custom_components.grundfos_ble.coordinator.LINK_TIMEOUT", 0.01):
        async with coordinator._linked():
            outcome = await flow._async_pair(PUMP_ADDRESS)
    assert outcome.error == "pump_busy"
    assert not coordinator._paused


def test_pairing_waits_longer_than_a_change_can_take() -> None:
    # Two tries, each with a connection that times out twice and one silent request, and a turn.
    assert LINK_TIMEOUT > 2 * 31 + WRITE_TIMEOUT + READ_BACK_TIMEOUT + 30
    assert LINK_TIMEOUT > 2 * POLL_TIMEOUT
