"""Regular AUTOADAPT selection; installed as the HA select platform."""

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alpha3_controls import MODE_OPTIONS
from .alpha3_live import Alpha3ConfigEntry, Alpha3Coordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Alpha3ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the mode select if the controls were opted in."""
    coordinator = entry.runtime_data
    if getattr(coordinator, "controls", None) is not None:
        async_add_entities([Alpha3ModeSelect(coordinator)])


class Alpha3ModeSelect(CoordinatorEntity["Alpha3Coordinator"], SelectEntity):
    """Select one of the three verified AUTOADAPT modes."""

    _attr_has_entity_name = True
    _attr_translation_key = "alpha3_mode"
    # HA declares _attr_options as an instance attribute, so ClassVar would not type-check.
    _attr_options: list[str] = list(MODE_OPTIONS.values())  # noqa: RUF012
    _attr_icon = "mdi:water-pump"

    def __init__(self, coordinator: Alpha3Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_alpha3_control_mode"
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        """Available while the controls are unlocked, idle and the mode is known."""
        controls = self.coordinator.controls
        assert controls is not None  # this select exists only with controls
        return (
            super().available
            and not controls.locked
            and not controls.busy
            and self.current_option is not None
        )

    @property
    def current_option(self) -> str | None:
        """Return the mode name of the last polled control mode code."""
        code: int | None = (self.coordinator.data or {}).get("control_mode_code")
        return None if code is None else MODE_OPTIONS.get(code)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the lock state and the last operation result."""
        controls = self.coordinator.controls
        assert controls is not None  # this select exists only with controls
        report = controls.report or {}
        return {
            "experimental": True,
            "control_locked": controls.locked,
            "last_operation_success": report.get("success"),
            "last_operation_phase": report.get("diagnostic", {}).get("phase"),
        }

    async def async_select_option(self, option: str) -> None:
        """Run one explicit mode change."""
        controls = self.coordinator.controls
        assert controls is not None  # this select exists only with controls
        await controls.async_select(option)
