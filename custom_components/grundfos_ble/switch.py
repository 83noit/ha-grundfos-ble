"""Automatic night setback switch; installed as the HA switch platform."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alpha3_live import Alpha3ConfigEntry, Alpha3Coordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Alpha3ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the night setback switch if the controls were opted in."""
    coordinator = entry.runtime_data
    if getattr(coordinator, "controls", None) is not None:
        async_add_entities([Alpha3NightSetbackSwitch(coordinator)])


class Alpha3NightSetbackSwitch(CoordinatorEntity["Alpha3Coordinator"], SwitchEntity):
    """The pump's automatic night setback; the state is the value read back from the pump."""

    _attr_has_entity_name = True
    _attr_translation_key = "alpha3_night_setback"
    _attr_icon = "mdi:weather-night"

    def __init__(self, coordinator: Alpha3Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_alpha3_night_setback"
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        """Available with a fresh state, a known status, no lock and no running operation."""
        controls = self.coordinator.controls
        assert controls is not None  # this switch exists only with controls
        return (
            super().available
            and not controls.locked
            and not controls.busy
            and (self.coordinator.data or {}).get("autonight") in ("on", "off")
        )

    @property
    def is_on(self) -> bool | None:
        """Return whether the pump reported the night setback on."""
        status = (self.coordinator.data or {}).get("autonight")
        return None if status not in ("on", "off") else status == "on"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Mark the entity as experimental."""
        return {"experimental": True}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch the night setback on; verified by read-back, never retried."""
        controls = self.coordinator.controls
        assert controls is not None  # this switch exists only with controls
        await controls.async_set_autonight(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch the night setback off; verified by read-back, never retried."""
        controls = self.coordinator.controls
        assert controls is not None  # this switch exists only with controls
        await controls.async_set_autonight(False)
