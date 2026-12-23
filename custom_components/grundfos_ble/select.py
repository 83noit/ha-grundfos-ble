"""Select: the control mode, among those the owner chose."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from grundfos_ble import ControlMode

from .const import CAP_OPERATION
from .control import mode_name
from .coordinator import GrundfosConfigEntry, GrundfosCoordinator
from .entity import GrundfosEntity, supported

PARALLEL_UPDATES = 0  # the coordinator sends one change at a time


@dataclass(frozen=True, kw_only=True)
class GrundfosSelectDescription(SelectEntityDescription):
    """The control mode select."""

    requires: tuple[str, ...] = (CAP_OPERATION,)


CONTROL_MODE = GrundfosSelectDescription(key="control_mode", translation_key="control_mode")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrundfosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the select when the owner chose at least one mode."""
    coordinator = entry.runtime_data
    async_add_entities(
        GrundfosModeSelect(coordinator, description)
        for description in supported(
            hass,
            "select",
            coordinator,
            (CONTROL_MODE,),
            allowed=bool(coordinator.permissions.modes),
        )
    )


class GrundfosModeSelect(GrundfosEntity, SelectEntity):
    """The control mode the pump runs."""

    def __init__(
        self, coordinator: GrundfosCoordinator, description: GrundfosSelectDescription
    ) -> None:
        """List the modes the owner chose."""
        super().__init__(coordinator, description)
        self._attr_options = [mode_name(mode) for mode in coordinator.permissions.modes]

    @property
    def current_option(self) -> str | None:
        """What the pump runs; unknown when that isn't one of the chosen modes."""
        operation = self.coordinator.data.operation
        if self.coordinator.must_read or operation is None:
            return None
        if operation.control_mode not in self.coordinator.permissions.modes:
            return None
        return mode_name(operation.control_mode)

    async def async_select_option(self, option: str) -> None:
        """Select a mode; the pump runs it at the setpoint it has stored for it."""
        mode = ControlMode[option.upper()]
        await self.coordinator.async_write(
            self.entity_description.key, lambda pump: pump.set_control_mode(mode), mode=mode
        )
