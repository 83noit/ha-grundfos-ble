"""A pump that answers an object in a data version this integration can't read.

A pump software update can change an object's version (the ALPHA HWR's motor state went from
2 to 3 between pump software V03 and V04). The library refuses such a reply rather than guess
its layout; the integration keeps everything else it can read.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import time
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grundfos_ble.const import (
    CONF_BLE_SOFTWARE_VERSION,
    CONF_SOFTWARE_VERSION,
    DOMAIN,
    ISSUE_UNKNOWN_DATA_VERSION,
    ISSUE_UNREACHABLE,
    OUTAGE_ISSUE_AFTER,
    SOFTWARE_CHECK_INTERVAL,
    SOFTWARE_CHECK_RETRY,
)
from custom_components.grundfos_ble.diagnostics import async_get_config_entry_diagnostics
from grundfos_ble.genibus import classic
from grundfos_ble.genibus.apdu import Apdu, DataClass
from grundfos_ble.genibus.objects import ObjectRef, get_request
from grundfos_ble.genibus.telegram import Telegram
from grundfos_ble.testing import Exchange

from .conftest import PUMP_ADDRESS, PUMP_NAME, FakeProxyScanner, ReplayTransport
from .test_init import COORDINATOR_TRANSPORT, _loaded, _reauth_flows
from .test_review_fixes import FULL, _issue

COORDINATOR_MODULE = "custom_components.grundfos_ble.coordinator"
PROCESS_VALUES = Telegram.request(get_request(ObjectRef(93, 290))).encode()
MOTOR_STATE = Telegram.request(get_request(ObjectRef(87, 69))).encode()
STATISTICS = Telegram.request(get_request(ObjectRef(93, 1))).encode()


def _with_version(exchange: Exchange, version: int) -> Exchange:
    """Return ``exchange`` with its reply's object header carrying ``version``."""
    data = bytearray(Telegram.decode(exchange.reply).apdu.data)
    data[3] = version
    reply = Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, bytes(data)),)).encode()
    return Exchange(exchange.request, reply, exchange.comment)


def _pump(versions: dict[bytes, int]) -> Callable[..., ReplayTransport]:
    """A full recorded pump whose replies to ``versions``' requests carry another version."""

    def factory(*_args: Any, **_kwargs: Any) -> ReplayTransport:
        return ReplayTransport(
            [_with_version(e, versions[e.request]) if e.request in versions else e for e in FULL]
        )

    return factory


async def test_an_unknown_motor_state_keeps_flow_and_head(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({MOTOR_STATE: 9})):
        coordinator = await _loaded(hass, config_entry_full, proxy)
    assert coordinator.consecutive_failures == 0
    measurements = coordinator.data.measurements
    assert measurements is not None
    assert measurements.flow_m3h is not None
    assert measurements.head_m is not None
    assert measurements.power_w is None
    assert measurements.speed_rpm is None
    assert coordinator.data.statistics is not None  # the optional reads go on
    power = hass.states.get("sensor.test_pump_power")
    assert power is not None
    assert power.state == "unknown"
    flow = hass.states.get("sensor.test_pump_flow")
    assert flow is not None
    assert flow.state not in ("unknown", "unavailable")


async def test_an_unknown_process_values_object_keeps_the_motor_values(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({PROCESS_VALUES: 9})):
        coordinator = await _loaded(hass, config_entry_full, proxy)
    measurements = coordinator.data.measurements
    assert measurements is not None
    assert measurements.flow_m3h is None
    assert measurements.power_w is not None


async def test_neither_measurement_object_readable_fails_the_poll(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({PROCESS_VALUES: 9, MOTOR_STATE: 9})):
        coordinator = await _loaded(hass, config_entry_full, proxy)
    assert coordinator.consecutive_failures == 1
    assert coordinator.data.measurements is None
    assert coordinator.last_error is not None
    assert "ObjectVersionError" in coordinator.last_error


async def test_a_malformed_measurement_frame_still_fails_the_poll(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    """Only a version the integration can't read is tolerated; a short object is a fault."""

    def factory(*_args: Any, **_kwargs: Any) -> ReplayTransport:
        short = bytes.fromhex("00 0100 03 000004") + bytes(4)  # motor state, 4 bytes of 41
        reply = Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, short),)).encode()
        return ReplayTransport(
            [Exchange(e.request, reply) if e.request == MOTOR_STATE else e for e in FULL]
        )

    with patch(COORDINATOR_TRANSPORT, side_effect=factory):
        coordinator = await _loaded(hass, config_entry_full, proxy)
    assert coordinator.consecutive_failures == 1
    assert coordinator.data.measurements is None
    assert coordinator.last_error is not None
    assert "need 24" in coordinator.last_error


async def test_unreadable_data_raises_one_issue_that_closes_on_a_good_poll(
    hass: HomeAssistant,
    config_entry_full: MockConfigEntry,
    proxy: FakeProxyScanner,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({MOTOR_STATE: 9})):
        coordinator = await _loaded(hass, config_entry_full, proxy)
        await coordinator._async_poll()
    issue = _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION)
    assert issue is not None
    assert not issue.is_fixable
    assert issue.translation_placeholders == {
        "name": PUMP_NAME,
        "object": "motor state",
        "received": "9",
        "expected": "3 or 2",  # grundfos-ble 0.6.0 also reads motor-state v2
        "software": "92975974V01.05.00.00888",
    }
    assert caplog.text.count("raising a repair issue") == 1  # not once per poll
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry_full)
    (unreadable,) = diagnostics["unreadable_objects"]
    assert unreadable["object"] == "motor_state"
    assert unreadable["version"] == 9
    assert unreadable["reads_versions"][0] == 3
    assert unreadable["frame"].startswith("24 ")

    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({})):
        await coordinator._async_poll()
    assert _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION) is None
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry_full)
    assert diagnostics["unreadable_objects"] == []


async def test_an_optional_object_in_an_unknown_version_raises_the_issue(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({STATISTICS: 9})):
        coordinator = await _loaded(hass, config_entry_full, proxy)
    assert coordinator.data.statistics is None
    assert coordinator.data.energy_kwh is not None
    issue = _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION)
    assert issue is not None
    assert issue.translation_placeholders["object"] == "statistics"


async def test_mixed_faults_with_unreadable_data_never_say_unreachable(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    """The process values are refused outright and the motor state is in a new version."""

    def factory(*_args: Any, **_kwargs: Any) -> ReplayTransport:
        absent = Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, b"\x04"),)).encode()  # status 4
        transport = _pump({MOTOR_STATE: 9})()
        transport.exchanges = [
            Exchange(e.request, absent) if e.request == PROCESS_VALUES else e
            for e in transport.exchanges
        ]
        return transport

    with patch(COORDINATOR_TRANSPORT, side_effect=factory):
        coordinator = await _loaded(hass, config_entry_full, proxy)
        coordinator._failing_since = time.monotonic() - OUTAGE_ISSUE_AFTER - 1
        await coordinator._async_poll()
    assert coordinator.data.measurements is None
    assert coordinator.last_error is not None
    assert "ObjectVersionError" not in coordinator.last_error  # another fault ended the poll
    assert _issue(hass, config_entry_full, ISSUE_UNREACHABLE) is None
    issue = _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION)
    assert issue is not None
    assert issue.translation_placeholders["object"] == "motor state"


async def test_an_issue_left_by_a_reload_closes_on_the_next_good_poll(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({MOTOR_STATE: 9})):
        await _loaded(hass, config_entry_full, proxy)
    assert _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION) is not None
    ir.async_create_issue(  # as a coordinator that did not unload cleanly would leave it
        hass,
        DOMAIN,
        f"{ISSUE_UNKNOWN_DATA_VERSION}_{config_entry_full.entry_id}",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_UNKNOWN_DATA_VERSION,
    )
    coordinator = config_entry_full.runtime_data
    coordinator._version_issue = None  # a fresh coordinator knows nothing of it
    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({})):
        await coordinator._async_poll()
    assert _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION) is None


async def test_unloading_closes_the_issue(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({MOTOR_STATE: 9})):
        await _loaded(hass, config_entry_full, proxy)
    assert _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION) is not None
    assert await hass.config_entries.async_unload(config_entry_full.entry_id)
    assert _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION) is None


async def test_a_poll_failing_on_unreadable_data_never_says_unreachable(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    both = _pump({PROCESS_VALUES: 9, MOTOR_STATE: 9})
    with patch(COORDINATOR_TRANSPORT, side_effect=both):
        coordinator = await _loaded(hass, config_entry_full, proxy)
        coordinator._failing_since = time.monotonic() - OUTAGE_ISSUE_AFTER - 1
        await coordinator._async_poll()
    assert _issue(hass, config_entry_full, ISSUE_UNREACHABLE) is None
    issue = _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION)
    assert issue is not None
    assert issue.translation_placeholders["object"] == "process values"
    assert _reauth_flows(hass) == []


# --- noticing a pump software update ---

NEW_SOFTWARE = "92975974V02.00.00.00001"
NEW_BLE_SOFTWARE = "93127901V06.00.03.00001"  # unchanged


def _string(string_id: int, value: str) -> Exchange:
    request = Telegram.request(classic.get_request(DataClass.ASCII_STRINGS, (string_id,)))
    reply = Telegram(0x24, 0xF8, 0xE7, (Apdu(7, 0, value.encode() + b"\0"),))
    return Exchange(request.encode(), reply.encode())


def _updated_pump(
    versions: dict[bytes, int] | None = None, sent: list[list[bytes]] | None = None
) -> Callable[..., ReplayTransport]:
    """A full recorded pump that reports new pump software."""
    base = _pump(versions or {})

    def factory(*args: Any, **kwargs: Any) -> ReplayTransport:
        transport = base(*args, **kwargs)
        transport.exchanges += [_string(50, NEW_SOFTWARE), _string(58, NEW_BLE_SOFTWARE)]
        if sent is not None:
            sent.append(transport.sent)
        return transport

    return factory


def _asked_software(frames: list[bytes]) -> bool:
    return _string(50, "").request in frames


async def test_a_software_update_is_recorded_on_the_entry_and_the_device(
    hass: HomeAssistant,
    config_entry_full: MockConfigEntry,
    proxy: FakeProxyScanner,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sent: list[list[bytes]] = []
    with patch(COORDINATOR_TRANSPORT, side_effect=_updated_pump(sent=sent)):
        coordinator = await _loaded(hass, config_entry_full, proxy)
        await coordinator._async_poll()
    assert [_asked_software(frames) for frames in sent] == [True, False]  # first poll only
    assert coordinator.consecutive_failures == 0
    assert config_entry_full.data[CONF_SOFTWARE_VERSION] == NEW_SOFTWARE
    assert config_entry_full.data[CONF_BLE_SOFTWARE_VERSION] == NEW_BLE_SOFTWARE
    registry = dr.async_get(hass)
    (device,) = dr.async_entries_for_config_entry(registry, config_entry_full.entry_id)
    assert (DOMAIN, PUMP_ADDRESS) in device.identifiers
    assert device.sw_version == NEW_SOFTWARE
    assert "software version changed from 92975974V01.05.00.00888 to" in caplog.text
    assert "ble software version changed" not in caplog.text

    coordinator._software_checked_at -= SOFTWARE_CHECK_INTERVAL
    with patch(COORDINATOR_TRANSPORT, side_effect=_updated_pump(sent=sent)):
        await coordinator._async_poll()
    assert _asked_software(sent[-1])  # a day later, again
    assert caplog.text.count("software version changed") == 1  # nothing new to record


async def test_unreadable_data_prompts_a_software_check_named_in_the_issue(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    sent: list[list[bytes]] = []
    old = _pump({})

    def before_the_update(*args: Any, **kwargs: Any) -> ReplayTransport:
        transport = old(*args, **kwargs)
        transport.exchanges += [
            _string(50, "92975974V01.05.00.00888"),
            _string(58, NEW_BLE_SOFTWARE),
        ]
        return transport

    with patch(COORDINATOR_TRANSPORT, side_effect=before_the_update):
        coordinator = await _loaded(hass, config_entry_full, proxy)  # first check: unchanged
    with patch(COORDINATOR_TRANSPORT, side_effect=_updated_pump({MOTOR_STATE: 9}, sent)):
        await coordinator._async_poll()
        await coordinator._async_poll()
    assert [_asked_software(frames) for frames in sent] == [True, False]  # once per new error
    issue = _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION)
    assert issue is not None
    assert issue.translation_placeholders["software"] == NEW_SOFTWARE


async def test_a_failed_check_is_retried_and_updates_the_open_issue(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    sent: list[list[bytes]] = []
    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({MOTOR_STATE: 9})):
        coordinator = await _loaded(hass, config_entry_full, proxy)  # check: no answer
    issue = _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION)
    assert issue is not None
    assert issue.translation_placeholders["software"] == "92975974V01.05.00.00888"
    with patch(COORDINATOR_TRANSPORT, side_effect=_updated_pump({MOTOR_STATE: 9}, sent)):
        await coordinator._async_poll()  # within the hour: not asked again
        coordinator._software_checked_at -= SOFTWARE_CHECK_RETRY
        await coordinator._async_poll()
    assert [_asked_software(frames) for frames in sent] == [False, True]
    issue = _issue(hass, config_entry_full, ISSUE_UNKNOWN_DATA_VERSION)
    assert issue is not None
    assert issue.translation_placeholders["software"] == NEW_SOFTWARE


async def test_a_pump_that_does_not_answer_the_software_check_still_polls(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    with patch(COORDINATOR_TRANSPORT, side_effect=_pump({})):
        coordinator = await _loaded(hass, config_entry_full, proxy)
    assert coordinator.consecutive_failures == 0
    assert coordinator.data.energy_kwh is not None
    assert coordinator._software_checked_at is not None  # not retried every poll


async def test_a_slow_software_check_is_cut_short_and_keeps_the_poll(
    hass: HomeAssistant, config_entry_full: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    class Slow(ReplayTransport):
        async def request(self, telegram: Telegram, **kwargs: Any) -> Telegram:
            if telegram.encode() == _string(50, "").request:
                await asyncio.sleep(5)
            return await super().request(telegram, **kwargs)

    with (
        patch(f"{COORDINATOR_MODULE}.SOFTWARE_CHECK_TIMEOUT", 0.01),
        patch(COORDINATOR_TRANSPORT, side_effect=lambda *_a, **_k: Slow(list(FULL))),
    ):
        coordinator = await _loaded(hass, config_entry_full, proxy)
        coordinator._software_checked_at = None  # due again
        await coordinator._async_poll()
    assert coordinator._software_check_failed
    assert coordinator.consecutive_failures == 0
    assert coordinator.data.energy_kwh is not None
