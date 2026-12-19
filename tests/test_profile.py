"""The coordinator picks the pump's profile from the family and type pairing stored."""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grundfos_ble.const import CONF_FAMILY, CONF_TYPE, DOMAIN
from custom_components.grundfos_ble.coordinator import GrundfosCoordinator
from custom_components.grundfos_ble.sensor import _motor_field
from grundfos_ble import ALPHA2_GO, ALPHA3, ALPHA_HWR
from grundfos_ble.registry.base import Profile

from .conftest import ENTRY_DATA, PUMP_ADDRESS, PUMP_NAME


@pytest.mark.parametrize(
    ("identity", "profile"),
    [
        ({CONF_FAMILY: 52, CONF_TYPE: 1}, ALPHA3),
        ({CONF_FAMILY: 52, CONF_TYPE: 7}, ALPHA_HWR),
        ({}, ALPHA2_GO),  # paired before 0.5.0b3
        ({CONF_FAMILY: 52, CONF_TYPE: 99}, ALPHA2_GO),
    ],
)
async def test_the_coordinator_uses_the_stored_identity(
    hass: HomeAssistant, identity: dict[str, int], profile: Profile
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=PUMP_NAME,
        unique_id=PUMP_ADDRESS,
        data={**ENTRY_DATA, **identity},
    )
    entry.add_to_hass(hass)
    coordinator = GrundfosCoordinator(hass, logging.getLogger(__name__), entry)
    assert coordinator.profile is profile
    assert _motor_field(coordinator, "electronics_temperature_c") is (profile is not ALPHA3)
