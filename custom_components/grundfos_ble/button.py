"""Explicit GET-only acknowledgement; installed as the HA button platform."""

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alpha3_live import Alpha3ConfigEntry, Alpha3Coordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Alpha3ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the acknowledge and probe buttons that were opted in."""
    coordinator = entry.runtime_data
    buttons: list[ButtonEntity] = []
    if getattr(coordinator, "controls", None) is not None:
        buttons.append(Alpha3AcknowledgeButton(coordinator))
    if getattr(coordinator, "prober", None) is not None:
        buttons.append(Alpha3ProbeButton(coordinator))
    async_add_entities(buttons)


class Alpha3AcknowledgeButton(CoordinatorEntity["Alpha3Coordinator"], ButtonEntity):
    """Verify the pump state with GETs and unlock the controls; never writes."""

    _attr_has_entity_name = True
    _attr_translation_key = "alpha3_acknowledge"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:check-network-outline"

    def __init__(self, coordinator: Alpha3Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_alpha3_acknowledge"
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        """Offer the button only while the controls are locked and idle."""
        controls = self.coordinator.controls
        assert controls is not None  # this button exists only with controls
        # Can recover after a failed poll: the action itself verifies identity/state.
        return (
            controls.locked
            and not controls.busy
            and not self.coordinator.stopping
            and not self.coordinator.paused
        )

    async def async_press(self) -> None:
        """Run the acknowledgement session."""
        controls = self.coordinator.controls
        assert controls is not None  # this button exists only with controls
        await controls.async_acknowledge()


class Alpha3ProbeButton(CoordinatorEntity["Alpha3Coordinator"], ButtonEntity):
    """Explicit read-only diagnostic: GET the candidate objects once."""

    _attr_has_entity_name = True
    _attr_translation_key = "alpha3_probe"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:magnify-scan"

    def __init__(self, coordinator: Alpha3Coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_alpha3_probe"
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        """Offer the button while no session runs and polling is not stopped."""
        prober = self.coordinator.prober
        assert prober is not None  # this button exists only with a prober
        return not prober.busy and not self.coordinator.stopping and not self.coordinator.paused

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the last probe report."""
        prober = self.coordinator.prober
        assert prober is not None  # this button exists only with a prober
        return {"experimental": True, **(prober.report or {})}

    async def async_press(self) -> None:
        """Run one read-only probe session."""
        prober = self.coordinator.prober
        assert prober is not None  # this button exists only with a prober
        await prober.async_probe()
