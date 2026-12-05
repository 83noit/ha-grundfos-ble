"""Prepare status sensors and separately opted-in normal mode controls."""

from typing import Any

from homeassistant.components.sensor import SensorEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant

from .alpha3_controls import Alpha3Controls
from .alpha3_live import Alpha3Coordinator
from .alpha3_prober import Alpha3Prober

STATE_SENSORS = (
    SensorEntityDescription(
        key="control_mode_code",
        name="Control mode code",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="operation_mode_code",
        name="Operation mode code",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="control_source_code",
        name="Control source code",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_prepare_app(
    hass: HomeAssistant, entry: ConfigEntry[Any], coordinator: Alpha3Coordinator
) -> None:
    """Attach the opted-in controls and prober and choose the platforms to load."""
    coordinator.controls = None
    coordinator.prober = None
    coordinator.platforms = [Platform.SENSOR]
    if entry.options.get("alpha3_controls", False):
        controls = Alpha3Controls(hass, entry, coordinator)
        await controls.async_initialize()
        coordinator.controls = controls
        coordinator.platforms += [
            Platform.SELECT,
            Platform.BUTTON,
            Platform.NUMBER,
            Platform.SWITCH,
        ]
    if entry.options.get("alpha3_probe", False):
        # Read-only diagnostics: independent of the write opt-in.
        prober = Alpha3Prober(hass, entry, coordinator)
        await prober.async_initialize()
        coordinator.prober = prober
        if Platform.BUTTON not in coordinator.platforms:
            coordinator.platforms.append(Platform.BUTTON)
    # Last, so no optional module can replace the options: states and counters.
    coordinator.snapshot_options = {
        "include_states": True,
        "include_counters": True,
        "include_faults": True,
        "include_autonight": True,
        # Setpoint limits and stored setpoint are read (GET only) when the controls exist.
        "include_cp": coordinator.controls is not None,
    }
