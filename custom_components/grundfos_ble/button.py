"""Buttons: start and stop.

Buttons rather than one switch, so that turning everything off can't stop the pump and so that
starting can be allowed without stopping.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from grundfos_ble import GrundfosPump, OperationMode, WriteResult

from .const import CAP_OPERATION
from .coordinator import GrundfosConfigEntry, GrundfosCoordinator
from .entity import GrundfosEntity, supported

PARALLEL_UPDATES = 0  # the coordinator sends one change at a time


@dataclass(frozen=True, kw_only=True)
class GrundfosButtonDescription(ButtonEntityDescription):
    """A button, when it exists and the operation mode it can be pressed in."""

    press_fn: Callable[[GrundfosPump], Awaitable[WriteResult]]
    exists_fn: Callable[[GrundfosCoordinator], bool]
    pressed_in: OperationMode
    requires: tuple[str, ...] = (CAP_OPERATION,)


BUTTONS: tuple[GrundfosButtonDescription, ...] = (
    GrundfosButtonDescription(
        key="start",
        translation_key="start",
        exists_fn=lambda c: c.permissions.start,
        pressed_in=OperationMode.STOP,
        # Forced, as the button is also there when a pump that says it runs stands still.
        press_fn=lambda pump: pump.start(force=True),
    ),
    GrundfosButtonDescription(
        key="stop",
        translation_key="stop",
        # So that an action aimed at an area or a device leaves it alone.
        entity_category=EntityCategory.CONFIG,
        exists_fn=lambda c: c.permissions.stop,
        pressed_in=OperationMode.AUTO,
        press_fn=lambda pump: pump.stop(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrundfosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the buttons the owner allows."""
    coordinator = entry.runtime_data
    async_add_entities(
        GrundfosButton(coordinator, description)
        for description in supported(hass, "button", coordinator, BUTTONS)
    )


class GrundfosButton(GrundfosEntity, ButtonEntity):
    """Start or stop the pump."""

    entity_description: GrundfosButtonDescription

    @property
    def available(self) -> bool:
        """Start is there while the pump is stopped, stop while it runs.

        Start is also there when the motor of a pump that says it runs stands still.
        """
        operation = self.coordinator.data.operation
        if not super().available or operation is None:
            return False
        if operation.operation_mode == self.entity_description.pressed_in:
            return True
        return (
            self.entity_description.pressed_in is OperationMode.STOP
            and operation.operation_mode == OperationMode.AUTO
            and self._stands_still()
        )

    def _stands_still(self) -> bool:
        """Whether the motor is at rest in a pump that never rests by itself."""
        measurements = self.coordinator.data.measurements
        return (
            not self.coordinator.profile.may_rest
            and measurements is not None
            and measurements.speed_rpm == 0
        )

    async def async_press(self) -> None:
        """Send the command and wait until the pump reports it."""
        await self.coordinator.async_write(
            self.entity_description.key,
            self.entity_description.press_fn,
            starts=self.entity_description.pressed_in is OperationMode.STOP,
        )
