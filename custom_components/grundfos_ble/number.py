"""Numbers: each chosen mode's setpoint, and the flow limiters' limits when allowed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import (
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfLength,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from grundfos_ble import (
    ControlMode,
    FlowLimiter,
    GrundfosPump,
    OperationMode,
    WriteResult,
    setpoint_display,
    setpoint_wire,
)

from .const import CAP_MAX_FLOW_LIMITER, CAP_MIN_FLOW_LIMITER, CAP_OPERATION
from .control import SETPOINT_STEPS, mode_name
from .coordinator import GrundfosConfigEntry, GrundfosCoordinator
from .entity import GrundfosEntity, supported

PARALLEL_UPDATES = 0  # the coordinator sends one change at a time


@dataclass(frozen=True, kw_only=True)
class GrundfosLimitDescription(NumberEntityDescription):
    """One flow limiter's limit."""

    maximum: bool
    requires: tuple[str, ...] = (CAP_MAX_FLOW_LIMITER, CAP_MIN_FLOW_LIMITER)


LIMITS: tuple[GrundfosLimitDescription, ...] = tuple(
    GrundfosLimitDescription(
        key=key,
        translation_key=key,
        maximum=maximum,
        device_class=NumberDeviceClass.VOLUME_FLOW_RATE,
        native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
        native_step=SETPOINT_STEPS["m³/h"],
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
    )
    for key, maximum in (("max_flow_limit", True), ("min_flow_limit", False))
)


@dataclass(frozen=True, kw_only=True)
class GrundfosSetpointDescription(NumberEntityDescription):
    """The setpoint of one control mode."""

    control_mode: ControlMode
    exists_fn: Callable[[GrundfosCoordinator], bool]
    requires: tuple[str, ...] = (CAP_OPERATION,)


def _setpoint(mode: ControlMode, unit: str, step: float) -> GrundfosSetpointDescription:
    flow = mode is ControlMode.CONSTANT_FLOW
    return GrundfosSetpointDescription(
        key=f"{mode_name(mode)}_setpoint",
        translation_key=f"{mode_name(mode)}_setpoint",
        control_mode=mode,
        device_class=NumberDeviceClass.VOLUME_FLOW_RATE if flow else None,
        native_unit_of_measurement=unit,
        native_step=step,
        mode=NumberMode.BOX,
        exists_fn=lambda c: c.permissions.modes.get(mode) is not None,
    )


# One per mode, so that a value always means the same unit.
SETPOINTS: tuple[GrundfosSetpointDescription, ...] = (
    _setpoint(ControlMode.CONSTANT_PRESSURE, UnitOfLength.METERS, SETPOINT_STEPS["m"]),
    _setpoint(ControlMode.PROPORTIONAL_PRESSURE, UnitOfLength.METERS, SETPOINT_STEPS["m"]),
    _setpoint(ControlMode.CONSTANT_CURVE, REVOLUTIONS_PER_MINUTE, SETPOINT_STEPS["rpm"]),
    _setpoint(
        ControlMode.CONSTANT_FLOW,
        UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
        SETPOINT_STEPS["m³/h"],
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrundfosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the numbers the owner allows."""
    coordinator = entry.runtime_data
    async_add_entities(
        GrundfosSetpoint(coordinator, description)
        for description in supported(hass, "number", coordinator, SETPOINTS)
    )
    async_add_entities(
        GrundfosFlowLimit(coordinator, description)
        for description in supported(
            hass, "number", coordinator, LIMITS, allowed=coordinator.permissions.flow_limiters
        )
    )


class GrundfosSetpoint(GrundfosEntity, NumberEntity):
    """A mode's setpoint, there only while the pump runs that mode."""

    entity_description: GrundfosSetpointDescription

    @property
    def available(self) -> bool:
        """Unavailable in another mode, and while stopped: a stopped pump reports 0."""
        operation = self.coordinator.data.operation
        mode = self.entity_description.control_mode
        return (
            super().available
            and operation is not None
            and operation.operation_mode == OperationMode.AUTO
            and operation.control_mode == mode
            and mode in self.coordinator.setpoint_ranges
        )

    @property
    def native_min_value(self) -> float:
        """The pump's lowest setpoint or the owner's, whichever is higher."""
        mode = self.entity_description.control_mode
        found = self.coordinator.setpoint_ranges.get(mode)
        minimum = setpoint_display(mode, self.coordinator.permissions.modes[mode] or 0.0)
        return round(max(0.0 if found is None else found.low, minimum[0] if minimum else 0.0), 3)

    @property
    def native_max_value(self) -> float:
        """The pump's highest setpoint."""
        found = self.coordinator.setpoint_ranges.get(self.entity_description.control_mode)
        return self.native_min_value if found is None else round(found.high, 3)

    @property
    def native_value(self) -> float | None:
        """What the pump runs at; unknown until it is read after an unconfirmed change."""
        operation = self.coordinator.data.operation
        if self.coordinator.must_read or operation is None or operation.setpoint_display is None:
            return None
        return round(operation.setpoint_display[0], 2)

    async def async_set_native_value(self, value: float) -> None:
        """Set the setpoint, unless the pump has left this mode since the last reading."""
        mode = self.entity_description.control_mode
        wire = setpoint_wire(mode, value)
        assert wire is not None  # every mode in SETPOINTS has a unit
        await self.coordinator.async_write(
            self.entity_description.key,
            lambda pump: pump.set_setpoint(mode, wire, only_if_running=True),
            mode=mode,
        )


class GrundfosFlowLimit(GrundfosEntity, NumberEntity):
    """The limit a flow limiter holds, whether or not it is on."""

    entity_description: GrundfosLimitDescription

    @property
    def _range(self) -> tuple[float, float] | None:
        name = "max" if self.entity_description.maximum else "min"
        return self.coordinator.limiter_ranges.get(name)

    @property
    def available(self) -> bool:
        """Unavailable until the pump has given the range it accepts."""
        return super().available and self._range is not None

    @property
    def native_min_value(self) -> float:
        """Lowest limit the pump accepts."""
        return 0.0 if self._range is None else round(self._range[0], 3)

    @property
    def native_max_value(self) -> float:
        """Highest limit the pump accepts."""
        return 0.0 if self._range is None else round(self._range[1], 3)

    @property
    def native_value(self) -> float | None:
        """What the pump holds; unknown until it is read after an unconfirmed change."""
        data = self.coordinator.data
        limiter = data.max_limiter if self.entity_description.maximum else data.min_limiter
        if self.coordinator.must_read or limiter is None or limiter.limit_m3h is None:
            return None
        return round(limiter.limit_m3h, 3)

    async def async_set_native_value(self, value: float) -> None:
        """Set the limit and leave the limiter on or off, as the pump has it now."""
        maximum = self.entity_description.maximum

        async def change(pump: GrundfosPump) -> WriteResult:
            limiters: tuple[FlowLimiter, FlowLimiter] = await pump.read_flow_limiters()
            enabled = limiters[0 if maximum else 1].enabled
            return await pump.set_flow_limiter(maximum=maximum, enabled=enabled, limit_m3h=value)

        await self.coordinator.async_write(self.entity_description.key, change)
