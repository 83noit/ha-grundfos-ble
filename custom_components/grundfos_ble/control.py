"""What the owner lets Home Assistant change, from the entry's options.

The library enforces the rules (:class:`~grundfos_ble.WritePermissions`, the pump's own range and
state). This module only turns the owner's choices into those permissions, and reads what the
options form needs to offer them.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
import logging
import math
from typing import Any

from grundfos_ble import (
    Command,
    ControlMode,
    ControlSource,
    GrundfosPump,
    NotSupported,
    OperationMode,
    OperationState,
    ProtocolError,
    RefusalReason,
    WritePermissions,
    WriteRefused,
    setpoint_display,
    setpoint_wire,
)
from grundfos_ble.genibus.apdu import DataClass, Operation
from grundfos_ble.genibus.telegram import Telegram
from grundfos_ble.registry.base import Profile

from .const import (
    OPT_ALLOW_AUTONIGHT,
    OPT_ALLOW_CONTROL,
    OPT_ALLOW_FLOW_LIMITERS,
    OPT_ALLOW_STOP,
    OPT_MINIMUMS,
    OPT_MODES,
)

_LOGGER = logging.getLogger(__name__)

SETPOINT_STEPS = {"m": 0.1, "rpm": 1.0, "m³/h": 0.05}
"""Step of a setpoint field, by display unit."""


def mode_name(mode: int) -> str:
    """Return the option and translation key of a control mode."""
    return ControlMode(mode).name.lower()


def holds_write(frames: Iterable[tuple[str, bytes]]) -> bool:
    """Whether recorded traffic holds anything sent that isn't plainly a question."""
    for direction, frame in frames:
        if direction != "tx":
            continue
        try:
            apdus = Telegram.decode(frame).apdus
        except ProtocolError:
            return True
        if any(a.op != Operation.GET or a.data_class == DataClass.COMMANDS for a in apdus):
            return True
    return False


def permissions_from(options: Mapping[str, Any], profile: Profile) -> WritePermissions:
    """Build the library's permissions from the owner's options; nothing when control is off.

    A mode that has a setpoint but no usable minimum is left out, so it can't be selected.
    """
    if not options.get(OPT_ALLOW_CONTROL) or not profile.writes_enabled:
        return WritePermissions()
    minimums = options.get(OPT_MINIMUMS, {})
    modes: dict[int, float | None] = {}
    for mode, control in profile.controls.modes.items():
        name = mode_name(mode)
        if name not in options.get(OPT_MODES, ()):
            continue
        if control.setpoint is None:
            modes[mode] = None
            continue
        chosen = minimums.get(name)
        minimum = None if chosen is None else setpoint_wire(mode, float(chosen))
        if minimum is None or not math.isfinite(minimum) or minimum <= 0:
            _LOGGER.warning("Control mode %s has no usable minimum, so it is not offered", name)
            continue
        modes[mode] = minimum
    start = may_start_and_stop(profile)
    return WritePermissions(
        modes=modes,
        start=start,
        stop=start and bool(options.get(OPT_ALLOW_STOP)),
        flow_limiters=bool(options.get(OPT_ALLOW_FLOW_LIMITERS)) and profile.controls.flow_limiters,
        autonight=bool(options.get(OPT_ALLOW_AUTONIGHT)) and profile.controls.autonight,
    )


def may_start_and_stop(profile: Profile) -> bool:
    """Whether this library release starts and stops this pump."""
    return profile.start_stop_enabled and {Command.START, Command.STOP} <= profile.controls.commands


def show_setpoint(mode: int, value: float | None) -> str:
    """Return a wire setpoint of ``mode`` as text in the owner's units."""
    shown = None if value is None else setpoint_display(mode, value)
    return "?" if shown is None else f"{shown[0]:.5g} {shown[1]}"


def refusal(err: WriteRefused | NotSupported, mode: ControlMode) -> tuple[str, dict[str, str]]:
    """Return the translation key and placeholders of a refusal; ``mode`` gives the units."""
    if isinstance(err, NotSupported):
        return "refused_not_supported", {}
    key = f"refused_{err.reason}"
    if err.operation is not None:
        if err.operation.operation_mode == OperationMode.STOP:
            key = "refused_stopped"
        elif (
            err.reason is RefusalReason.CONTROL_SOURCE
            and err.operation.control_source == ControlSource.AUTONIGHT
        ):
            key = "refused_autonight"
    return key, {
        "value": show_setpoint(mode, err.value),
        "low": show_setpoint(mode, err.low),
        "high": show_setpoint(mode, err.high),
        "limit": show_setpoint(mode, err.low if err.high is None else err.high),
    }


def runs_above_minimum(
    operation: OperationState, stored: float | None, permissions: WritePermissions
) -> bool:
    """Whether a reading shows the pump running, and set to run, at or above the minimum.

    Only used to close the notice that says it may not be. A mode without a minimum counts.
    """
    if operation.operation_mode != OperationMode.AUTO:
        return False
    minimum = permissions.modes.get(operation.control_mode)
    if minimum is None:
        return True
    lowest = minimum * (1 - 1e-4)
    return all(value is not None and value >= lowest for value in (operation.setpoint, stored))


@dataclass(frozen=True, slots=True)
class SetpointRange:
    """A mode's setpoint as the pump holds it, in display units."""

    unit: str
    low: float
    high: float
    stored: float | None

    @property
    def step(self) -> float:
        """Step for an input field."""
        return SETPOINT_STEPS[self.unit]

    @property
    def field_range(self) -> tuple[float, float]:
        """The range on whole steps, inside the pump's own."""
        step = self.step
        low = math.ceil(round(self.low / step, 3)) * step
        high = math.floor(round(self.high / step, 3)) * step
        return round(low, 3), round(high, 3)


@dataclass(frozen=True, slots=True)
class ControlFacts:
    """What the pump said about itself when its owner turned control on."""

    family: int
    type: int
    profile: Profile
    ranges: dict[int, SetpointRange] = field(default_factory=dict)
    """Range per control mode with a setpoint; a mode whose range could not be read is absent."""


async def read_setpoint_ranges(
    pump: GrundfosPump, modes: Collection[int] | None = None
) -> dict[int, SetpointRange]:
    """Read the range and stored setpoint of ``modes``, or of every mode that can be selected."""
    ranges: dict[int, SetpointRange] = {}
    for mode, control in pump.profile.controls.modes.items():
        if control.setpoint is None or (modes is not None and mode not in modes):
            continue
        try:
            limits = await pump.read_factory_limits(ControlMode(mode))
            stored = (await pump.read_user_setpoint(ControlMode(mode))).setpoint
        except (NotSupported, ProtocolError) as err:
            _LOGGER.debug("No setpoint range for control mode %s: %s", mode, err)
            continue
        low = None if limits.min is None else setpoint_display(mode, limits.min)
        high = None if limits.max is None else setpoint_display(mode, limits.max)
        if low is None or high is None or not low[0] < high[0]:
            continue
        shown = None if stored is None else setpoint_display(mode, stored)
        ranges[mode] = SetpointRange(low[1], low[0], high[0], None if shown is None else shown[0])
    return ranges


async def read_limiter_range(pump: GrundfosPump, name: str) -> tuple[float, float] | None:
    """Read the range of the ``max`` or ``min`` flow limiter in m³/h."""
    spec = pump.spec(f"{name}_flow_limiter_range")
    values = spec.decode((await pump.get_object(spec)).data)
    low, high = values["lower_m3s"], values["upper_m3s"]
    if low is None or high is None or not low < high:
        return None
    return low * 3600, high * 3600
