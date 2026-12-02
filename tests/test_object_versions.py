"""A pump that answers an object in a data version this integration can't read.

A pump software update can change an object's version (the ALPHA HWR's motor state went from
2 to 3 between pump software V03 and V04). The library refuses such a reply rather than guess
its layout; the integration keeps everything else it can read.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from grundfos_ble.genibus.apdu import Apdu
from grundfos_ble.genibus.objects import ObjectRef, get_request
from grundfos_ble.genibus.telegram import Telegram
from grundfos_ble.testing import Exchange

from .conftest import FakeProxyScanner, ReplayTransport
from .test_init import COORDINATOR_TRANSPORT, _loaded
from .test_review_fixes import FULL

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
