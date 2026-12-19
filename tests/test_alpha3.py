"""An ALPHA3 (family 52, type 1), polled through the library from a real pump's recording."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grundfos_ble.const import (
    CONF_CAPABILITIES,
    CONF_FAMILY,
    CONF_MODEL,
    CONF_TYPE,
    DOMAIN,
)
from grundfos_ble import ALPHA3
from grundfos_ble.testing import load_fixture

from .conftest import (
    ENTRY_DATA,
    LIB_FIXTURES,
    PUMP_ADDRESS,
    PUMP_NAME,
    SERVICE_DATA_ALPHA3,
    FakeProxyScanner,
    ReplayTransport,
)

RECORDING = LIB_FIXTURES.parent / "alpha3" / "captured-2026-12-19.hex"
CAPABILITIES = ["alarms", "autonight", "energy", "operation", "statistics", "warnings"]


@pytest.fixture
def alpha3_entry() -> MockConfigEntry:
    """An ALPHA3 entry as pairing with 0.5.0b3 stores it."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=PUMP_NAME,
        unique_id=PUMP_ADDRESS,
        data={
            **ENTRY_DATA,
            CONF_MODEL: "4m GSC ALPHA3 B",
            CONF_FAMILY: 52,
            CONF_TYPE: 1,
            CONF_CAPABILITIES: CAPABILITIES,
        },
    )


def _transport(*_args: Any, **_kwargs: Any) -> ReplayTransport:
    return ReplayTransport(load_fixture(RECORDING))


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state.state


async def test_an_alpha3_is_read_with_its_profile(
    hass: HomeAssistant, alpha3_entry: MockConfigEntry, proxy: FakeProxyScanner
) -> None:
    alpha3_entry.add_to_hass(hass)
    with patch("custom_components.grundfos_ble.coordinator.BleTransport", side_effect=_transport):
        assert await hass.config_entries.async_setup(alpha3_entry.entry_id)
        await hass.async_block_till_done()
        proxy.inject(service_data=SERVICE_DATA_ALPHA3)
        await hass.async_block_till_done()

    coordinator = alpha3_entry.runtime_data
    assert coordinator.profile is ALPHA3
    assert coordinator.consecutive_failures == 0
    measurements = coordinator.data.measurements
    assert measurements is not None
    assert measurements.flow_m3h == pytest.approx(0.058, abs=0.001)
    assert measurements.head_m == pytest.approx(1.21, abs=0.01)
    assert float(_state(hass, "sensor.test_pump_power")) == pytest.approx(3.99, abs=0.01)
    assert float(_state(hass, "sensor.test_pump_speed")) == pytest.approx(2419.4, abs=0.1)
    assert float(_state(hass, "sensor.test_pump_energy")) == pytest.approx(194.24, abs=0.01)
    assert _state(hass, "sensor.test_pump_control_mode") == "cp_autoadapt"
    assert coordinator.data.read >= {"operation", "alarms", "statistics", "energy", "autonight"}

    # No sensor for what an ALPHA3 does not have: it would never show a value.
    registry = er.async_get(hass)
    for key in ("electronics_temperature", "media_temperature", "max_flow_limit"):
        assert registry.async_get_entity_id("sensor", DOMAIN, f"{PUMP_ADDRESS}_{key}") is None
