"""Stored constant-pressure setpoint (metres of head); installed as the HA number platform."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alpha3_live import Alpha3ConfigEntry, Alpha3Coordinator
from .alpha3_setpoint import PA_PER_M


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Alpha3ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the setpoint number if the controls were opted in."""
    coordinator = entry.runtime_data
    if getattr(coordinator, "controls", None) is not None:
        async_add_entities([Alpha3SetpointNumber(coordinator)])


class Alpha3SetpointNumber(CoordinatorEntity["Alpha3Coordinator"], NumberEntity):
    """The constant-pressure setpoint stored in the pump, limited to the pump's own limits."""

    _attr_has_entity_name = True
    _attr_translation_key = "alpha3_cp_setpoint"
    _attr_native_unit_of_measurement = "m"
    _attr_native_step = 0.1
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:gauge"

    def __init__(self, coordinator: Alpha3Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_alpha3_cp_setpoint"
        self._attr_device_info = coordinator.device_info

    @property
    def _data(self) -> dict[str, Any]:
        return self.coordinator.data or {}

    @property
    def available(self) -> bool:
        """Available with a fresh state, known limits, no lock and no running operation."""
        controls = self.coordinator.controls
        assert controls is not None  # this number exists only with controls
        return (
            super().available
            and not controls.locked
            and not controls.busy
            and self._data.get("control_mode_code") in (14, 0)
            and all(
                self._data.get(key) is not None
                for key in ("cp_setpoint_pa", "cp_limit_min_pa", "cp_limit_max_pa")
            )
        )

    @property
    def native_min_value(self) -> float:
        """Return the pump's own lower limit in metres."""
        pa = self._data.get("cp_limit_min_pa")
        return 0.0 if pa is None else round(pa / PA_PER_M, 2)

    @property
    def native_max_value(self) -> float:
        """Return the pump's own upper limit in metres."""
        pa = self._data.get("cp_limit_max_pa")
        return 0.0 if pa is None else round(pa / PA_PER_M, 2)

    @property
    def native_value(self) -> float | None:
        """Return the stored setpoint read back from the pump, in metres."""
        pa = self._data.get("cp_setpoint_pa")
        return None if pa is None else round(pa / PA_PER_M, 3)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show the raw pascal values; the metre factor is inferred, not confirmed."""
        return {
            "experimental": True,
            "setpoint_pa": self._data.get("cp_setpoint_pa"),
            "limit_min_pa": self._data.get("cp_limit_min_pa"),
            "limit_default_pa": self._data.get("cp_limit_default_pa"),
            "limit_max_pa": self._data.get("cp_limit_max_pa"),
            "pa_per_m_inferred": PA_PER_M,
            "active": self._data.get("control_mode_code") == 0,
        }

    async def async_set_native_value(self, value: float) -> None:
        """Run one explicit, verified setpoint write."""
        controls = self.coordinator.controls
        assert controls is not None  # this number exists only with controls
        await controls.async_set_setpoint(value)
