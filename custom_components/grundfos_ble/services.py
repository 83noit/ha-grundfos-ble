"""The ``set_operation`` action: a control mode and its setpoint in one change."""

from __future__ import annotations

from typing import Final

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service
import probatio

from grundfos_ble import ControlMode, GrundfosPump, WriteResult, setpoint_wire

from .const import DOMAIN
from .control import mode_name
from .coordinator import GrundfosCoordinator

SERVICE_SET_OPERATION: Final = "set_operation"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_MODE: Final = "mode"
ATTR_SETPOINT: Final = "setpoint"

SCHEMA = probatio.Schema(
    {
        probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        probatio.Required(ATTR_MODE): probatio.In([mode_name(mode) for mode in ControlMode]),
        probatio.Optional(ATTR_SETPOINT): probatio.Coerce(float),
    }
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the action."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_OPERATION,
        _async_set_operation,
        schema=SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )


async def _async_set_operation(call: ServiceCall) -> ServiceResponse:
    """Select a mode, at ``setpoint`` or at the one the pump has stored for it.

    Unlike an entity's action, which Home Assistant skips without a word while the entity is
    unavailable, this fails when the pump can't be reached.
    """
    entry = service.async_get_config_entry(call.hass, DOMAIN, call.data[ATTR_CONFIG_ENTRY_ID])
    coordinator = getattr(entry, "runtime_data", None)
    if not isinstance(coordinator, GrundfosCoordinator):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="control_off",
            translation_placeholders={"name": entry.title},
        )
    mode = ControlMode[call.data[ATTR_MODE].upper()]
    setpoint: float | None = call.data.get(ATTR_SETPOINT)
    control = coordinator.profile.controls.modes.get(mode)
    if setpoint is not None and control is not None and control.setpoint is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_setpoint",
            translation_placeholders={"name": entry.title},
        )
    wire = None if setpoint is None else setpoint_wire(mode, setpoint)

    async def change(pump: GrundfosPump) -> WriteResult:
        if wire is None:
            return await pump.set_control_mode(mode)
        return await pump.set_setpoint(mode, wire)

    result = await coordinator.async_write("control_mode", change, mode=mode)
    if not call.return_response:
        return None
    operation = result.operation if coordinator.must_read else coordinator.data.operation
    shown = None if operation is None else operation.setpoint_display
    return {
        "outcome": str(result.outcome),
        "mode": None if operation is None else mode_name(operation.control_mode),
        "setpoint": None if shown is None else round(shown[0], 3),
        "unit": None if shown is None else shown[1],
    }
