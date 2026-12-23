"""Switches: AutoNight and the flow limiters, each only when the owner allows it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from grundfos_ble import GrundfosPump, WriteResult

from .const import CAP_AUTONIGHT, CAP_MAX_FLOW_LIMITER, CAP_MIN_FLOW_LIMITER
from .coordinator import GrundfosConfigEntry, GrundfosCoordinator
from .entity import GrundfosEntity, supported

PARALLEL_UPDATES = 0  # the coordinator sends one change at a time


@dataclass(frozen=True, kw_only=True)
class GrundfosSwitchDescription(SwitchEntityDescription):
    """A switch plus how to read it, how to write it and when it exists."""

    is_on_fn: Callable[[GrundfosCoordinator], bool | None]
    set_fn: Callable[[GrundfosPump, bool], Awaitable[WriteResult]]
    exists_fn: Callable[[GrundfosCoordinator], bool]
    requires: tuple[str, ...] = ()


# Configuration entities, so that an action aimed at an area or a device leaves them alone.
SWITCHES: tuple[GrundfosSwitchDescription, ...] = (
    GrundfosSwitchDescription(
        key="autonight",
        translation_key="autonight",
        entity_category=EntityCategory.CONFIG,
        requires=(CAP_AUTONIGHT,),
        exists_fn=lambda c: c.permissions.autonight,
        is_on_fn=lambda c: c.data.autonight,
        set_fn=lambda pump, on: pump.set_autonight(on),
    ),
    GrundfosSwitchDescription(
        key="max_flow_limiter",
        translation_key="max_flow_limiter",
        entity_category=EntityCategory.CONFIG,
        requires=(CAP_MAX_FLOW_LIMITER, CAP_MIN_FLOW_LIMITER),
        exists_fn=lambda c: c.permissions.flow_limiters,
        is_on_fn=lambda c: None if c.data.max_limiter is None else c.data.max_limiter.enabled,
        set_fn=lambda pump, on: pump.set_flow_limiter(maximum=True, enabled=on),
    ),
    GrundfosSwitchDescription(
        key="min_flow_limiter",
        translation_key="min_flow_limiter",
        entity_category=EntityCategory.CONFIG,
        requires=(CAP_MAX_FLOW_LIMITER, CAP_MIN_FLOW_LIMITER),
        exists_fn=lambda c: c.permissions.flow_limiters,
        is_on_fn=lambda c: None if c.data.min_limiter is None else c.data.min_limiter.enabled,
        set_fn=lambda pump, on: pump.set_flow_limiter(maximum=False, enabled=on),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrundfosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the switches the owner allows."""
    coordinator = entry.runtime_data
    async_add_entities(
        GrundfosSwitch(coordinator, description)
        for description in supported(hass, "switch", coordinator, SWITCHES)
    )


class GrundfosSwitch(GrundfosEntity, SwitchEntity):
    """A pump setting that is on or off, as the pump last reported it."""

    entity_description: GrundfosSwitchDescription

    @property
    def is_on(self) -> bool | None:
        """What the pump reports; unknown until it is read after an unconfirmed change."""
        if self.coordinator.must_read:
            return None
        return self.entity_description.is_on_fn(self.coordinator)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch it on."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch it off."""
        await self._async_set(False)

    async def _async_set(self, on: bool) -> None:
        description = self.entity_description
        await self.coordinator.async_write(
            description.key, lambda pump: description.set_fn(pump, on)
        )
