"""Opt-in regular controls for the ALPHA3 modes 13, 14, 15 and constant pressure.

No automatic SETs: every change follows an explicit Select or Number action. Persistent
locking prevents a timeout/cancellation/restart from silently rearming writes. Every change
is logged persistently, with the state before it, before anything is sent.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import logging
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from grundfos_ble import BleTransport

from .alpha3_autonight import (
    run_autonight_step,
    verify_autonight_after_disconnect,
)
from .alpha3_live import Alpha3Coordinator
from .alpha3_modes import (
    CONFIRMATION,
    STEPS,
    check_states,
    run_mode_step,
    slot_pressure,
    verify_after_disconnect,
)
from .alpha3_setpoint import (
    PA_PER_M,
    SETPOINT_MODES,
    flat_cp,
    run_setpoint_step,
    verify_setpoint_after_disconnect,
)

_LOGGER = logging.getLogger(__name__)
LOG_LIMIT = 200
"""Entries kept in the persistent operation log."""
MAX_STEP_UP_PA = 0.3 * PA_PER_M
"""Switching to constant pressure is refused when its stored setpoint is more than this
above the head the pump currently holds, so a mode change never raises the head by surprise."""

EXTERNAL_FIELDS = (
    "control_mode_code",
    "operation_mode_code",
    "control_source_code",
    "cp_setpoint_pa",
    "autonight",
)
"""Polled values whose change without an operation of this integration is logged as external."""
EXTERNAL_EVENT = "grundfos_ble_external_change"

MODE_OPTIONS: dict[int, str] = {
    0: "constant_pressure",
    1: "proportional_pressure",
    2: "constant_curve",
    13: "radiator_autoadapt",
    14: "underfloor_autoadapt",
    15: "combined_autoadapt",
}


class Alpha3Controls:
    """One exclusive, no-retry mode operation, sharing the sensor coordinator."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry[Any], coordinator: Alpha3Coordinator
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.busy = False
        self.locked = True  # Load storage before allowing any action.
        self.report: dict[str, Any] | None = None
        self.log: list[dict[str, Any]] = []
        self.seen: dict[str, Any] | None = None
        self.store: Store[dict[str, Any]] = Store(
            hass, 1, f"grundfos_ble.alpha3_controls.{entry.entry_id}"
        )
        self.log_store: Store[dict[str, Any]] = Store(
            hass, 1, f"grundfos_ble.alpha3_log.{entry.entry_id}"
        )
        coordinator.snapshot_options = {"include_states": True}

    async def async_initialize(self) -> None:
        """Load the persistent control lock; stay locked on invalid storage."""
        stored = await self.store.async_load()
        if stored is not None and not isinstance(stored, dict):
            raise HomeAssistantError("Invalid ALPHA3 control lock storage")
        self.locked = False if stored is None else stored.get("locked", True) is not False
        logged = await self.log_store.async_load()
        if logged is not None:
            entries = logged.get("entries") if isinstance(logged, dict) else None
            if not isinstance(entries, list):
                raise HomeAssistantError("Invalid ALPHA3 operation log storage")
            self.log = entries
            seen = logged.get("seen")
            self.seen = seen if isinstance(seen, dict) else None

    @property
    def last_entry(self) -> dict[str, Any] | None:
        """Return the newest operation log entry."""
        return self.log[-1] if self.log else None

    async def _log_begin(self, entry: dict[str, Any]) -> None:
        """Persist the start of an operation; nothing is sent when this fails."""
        entry["time_start"] = _now()
        self.log.append(entry)
        del self.log[:-LOG_LIMIT]
        await self._persist_log()

    async def _persist_log(self) -> None:
        await self.log_store.async_save({"entries": self.log, "seen": self.seen})

    @staticmethod
    def _seen_of(data: dict[str, Any]) -> dict[str, Any]:
        """Return the watched values of a snapshot, with the time they were read."""
        return {field: data.get(field) for field in EXTERNAL_FIELDS} | {"time": _now()}

    async def async_observe(self, data: dict[str, Any]) -> None:
        """Log a change of mode, setpoint or source that this integration did not make.

        Called with every successful poll; never raises, never talks to the pump. The first
        poll after an operation or a failure only sets the baseline. A change while Home
        Assistant was not running shows up at the next start with a long time window.
        """
        try:
            if self.busy:
                return
            current = self._seen_of(data)
            previous = self.seen
            if previous is None:
                self.seen = current
                await self._persist_log()
                return
            changes = {
                field: [previous.get(field), current[field]]
                for field in EXTERNAL_FIELDS
                if current[field] is not None
                and previous.get(field) is not None
                and _differs(previous[field], current[field])
            }
            if not changes:
                self.seen = current | {
                    field: previous.get(field)
                    for field in EXTERNAL_FIELDS
                    if current[field] is None
                }
                return
            entry = {
                "kind": "external",
                "changes": changes,
                "time_start": previous["time"],
                "time_end": current["time"],
            }
            self.log.append(entry)
            del self.log[:-LOG_LIMIT]
            self.seen = current
            self.hass.bus.async_fire(EXTERNAL_EVENT, dict(entry))
            await self._persist_log()
        except Exception as err:
            _LOGGER.debug("ALPHA3 change observation failed (%s)", type(err).__name__)

    async def _log_end(self, entry: dict[str, Any], **fields: Any) -> None:
        """Complete an entry; a failure to save is recorded but does not change the pump."""
        entry.update(fields, time_end=_now())
        try:
            await self._persist_log()
        except Exception as err:
            entry["log_save_error"] = type(err).__name__

    def _baseline(self, data: dict[str, Any]) -> dict[str, Any]:
        """Describe the state this change starts from, as last polled."""
        states = data.get("states") or {}
        return {
            "old_mode": data.get("control_mode_code"),
            "old_cp_setpoint_pa": data.get("cp_setpoint_pa"),
            "effective_setpoint_pa_before": data.get("effective_setpoint_pa"),
            "states_before": {ref: item.get("payload_hex") for ref, item in states.items()},
        }

    def _transport(self) -> BleTransport:
        paths = bluetooth.async_scanner_devices_by_address(
            self.hass, self.coordinator.address, connectable=True
        )
        device = next(
            (p.ble_device for p in paths if p.scanner.source == self.coordinator.source),
            None,
        )
        if device is None:
            raise HomeAssistantError("The bonded local Bluetooth adapter is unavailable")
        return BleTransport(
            device,
            name="Grundfos ALPHA3",
            pairing=False,
            max_attempts=1,
            connect_timeout=10.0,
        )

    @asynccontextmanager
    async def _exclusive(self) -> AsyncIterator[None]:
        coord = self.coordinator
        if self.busy or coord.paused or coord.stopping:
            raise HomeAssistantError("ALPHA3 is busy or stopping")
        if self.hass.config_entries.flow.async_progress_by_handler("grundfos_ble"):
            raise HomeAssistantError("Finish the Grundfos setup flow first")
        self.busy = True
        coord.pause_polling()
        coord.async_update_listeners()
        task = asyncio.current_task()
        try:
            await coord.async_wait_idle()
            if coord.stopping:
                raise HomeAssistantError("ALPHA3 is stopping")
            coord.poll_task = task
            yield
        finally:
            if coord.poll_task is task:
                coord.poll_task = None
            if not coord.stopping:
                coord.resume_polling()
            self.busy = False
            coord.async_update_listeners()

    async def _save(self, locked: bool) -> None:
        # Fail closed when arming; clear memory only after storage succeeds.
        if locked:
            self.locked = True
        await self.store.async_save({"locked": locked})
        self.locked = locked

    async def async_select(self, option: str) -> None:
        """Change the mode by one verified step, or refuse; never retried."""
        target = next((code for code, name in MODE_OPTIONS.items() if name == option), None)
        if target is None:
            raise HomeAssistantError("Only the three enabled AUTOADAPT modes can be selected")
        if self.locked:
            raise HomeAssistantError("Control locked: inspect the pump, then acknowledge")
        coord = self.coordinator
        data = coord.data or {}
        if not coord.last_update_success or data.get("control_mode_code") not in MODE_OPTIONS:
            raise HomeAssistantError("No fresh supported pump state")
        current = data["control_mode_code"]
        if target == current:
            # Do not echo the same setting as an alleged harmless write.
            await coord.async_request_refresh()
            return
        step = next((name for name, pair in STEPS.items() if pair == (current, target)), None)
        if step is None:
            raise HomeAssistantError(
                "This direct change is not verified; change via underfloor AUTOADAPT"
            )
        if target == 0:
            stored = data.get("cp_setpoint_pa")
            held = data.get("effective_setpoint_pa")
            if held is None and current == 2 and data.get("head_m") is not None:
                held = data["head_m"] * PA_PER_M  # the slot of the constant curve is rpm
            if (
                stored is None
                or (held is None and current != 2)
                or (held is not None and stored > held + MAX_STEP_UP_PA)
            ):
                raise HomeAssistantError(
                    "Set the constant pressure setpoint first (at most 0.3 m above the "
                    "current head); the stored value would raise the head"
                )
        entry = {"kind": "mode", "step": step, "new_mode": target, **self._baseline(data)}
        diagnostic = {
            "phase": "prepare",
            "set_attempted": False,
            "ack_confirmed": False,
            "step": step,
        }
        self.report = {"success": False, "diagnostic": diagnostic}
        async with self._exclusive():
            try:
                # Persist BEFORE sending anything, surviving HA power loss.
                await self._save(True)
                await self._log_begin(entry)
                result = await run_mode_step(
                    self._transport(),
                    expected_source=coord.source,
                    step=step,
                    confirmation=CONFIRMATION,
                    diagnostic=diagnostic,
                )
                diagnostic["phase"] = "prepare_reconnect"
                result["after_reconnect"] = await verify_after_disconnect(
                    self._transport(),
                    expected_source=coord.source,
                    mode=target,
                    diagnostic=diagnostic,
                )
                result["disconnect_verified"] = True
                diagnostic["phase"] = "complete"
                await self._save(False)
                self.report.update(success=True, result=result)
                # Never report old telemetry as fresh after changing the mode.
                new_data = _data_after(
                    result["after_reconnect"], target, {k: data.get(k) for k in _CP_DATA_KEYS}
                )
                self.seen = self._seen_of(new_data)  # our own change is not "external"
                await self._log_end(entry, success=True, **_outcome(diagnostic, result))
                coord.async_set_updated_data(new_data)
            except asyncio.CancelledError:
                self.report["cancelled"] = True
                self.seen = None  # state unclear: the next poll only sets a new baseline
                await self._log_end(entry, success=False, cancelled=True, phase=diagnostic["phase"])
                raise
            except Exception as err:
                self.report["error_type"] = type(err).__name__
                self.seen = None  # state unclear: the next poll only sets a new baseline
                await self._log_end(
                    entry,
                    success=False,
                    error_type=type(err).__name__,
                    phase=diagnostic["phase"],
                    ack_status=diagnostic.get("ack_status"),
                )
                raise HomeAssistantError(
                    f"ALPHA3 stopped at {diagnostic['phase']} "
                    f"({type(err).__name__}). No retry; "
                    "inspect the pump and acknowledge."
                ) from None
        # Polling is resumed before requesting a fresh complete sensor snapshot.
        await coord.async_request_refresh()

    async def async_set_setpoint(self, meters: float) -> None:
        """Write the stored constant-pressure setpoint (metres of head), or refuse."""
        if self.locked:
            raise HomeAssistantError("Control locked: inspect the pump, then acknowledge")
        coord = self.coordinator
        data = coord.data or {}
        mode = data.get("control_mode_code")
        keys = ("cp_limit_min_pa", "cp_limit_max_pa", "cp_setpoint_pa")
        if not coord.last_update_success or mode not in SETPOINT_MODES:
            raise HomeAssistantError("No fresh pump state in a mode that allows a setpoint")
        if any(data.get(key) is None for key in keys):
            raise HomeAssistantError("The pump's setpoint limits are not known")
        new_pa = float(meters) * PA_PER_M
        if not data["cp_limit_min_pa"] <= new_pa <= data["cp_limit_max_pa"]:
            raise HomeAssistantError("Outside the limits reported by this pump")
        if abs(new_pa - data["cp_setpoint_pa"]) < 1.0:
            await coord.async_request_refresh()  # same value: no write
            return
        entry = {"kind": "setpoint", "new_cp_setpoint_pa": new_pa, **self._baseline(data)}
        diagnostic: dict[str, Any] = {
            "phase": "prepare",
            "set_attempted": False,
            "ack_confirmed": False,
            "step": "setpoint",
        }
        self.report = {"success": False, "diagnostic": diagnostic}
        async with self._exclusive():
            try:
                await self._save(True)  # persist BEFORE sending anything
                await self._log_begin(entry)
                result = await run_setpoint_step(
                    self._transport(),
                    expected_source=coord.source,
                    new_pa=new_pa,
                    diagnostic=diagnostic,
                )
                diagnostic["phase"] = "prepare_reconnect"
                result["after_reconnect"] = await verify_setpoint_after_disconnect(
                    self._transport(),
                    expected_source=coord.source,
                    mode=result["mode"],
                    expected_payload_hex=result["expected_payload_hex"],
                    diagnostic=diagnostic,
                )
                result["disconnect_verified"] = True
                diagnostic["phase"] = "complete"
                await self._save(False)
                self.report.update(success=True, result=result)
                after = result["after_reconnect"]
                new_data = _data_after(after["states"], result["mode"], flat_cp(after["cp"]))
                self.seen = self._seen_of(new_data)  # our own change is not "external"
                await self._log_end(entry, success=True, **_outcome(diagnostic, result))
                coord.async_set_updated_data(new_data)
            except asyncio.CancelledError:
                self.report["cancelled"] = True
                self.seen = None  # state unclear: the next poll only sets a new baseline
                await self._log_end(entry, success=False, cancelled=True, phase=diagnostic["phase"])
                raise
            except Exception as err:
                self.report["error_type"] = type(err).__name__
                self.seen = None  # state unclear: the next poll only sets a new baseline
                await self._log_end(
                    entry,
                    success=False,
                    error_type=type(err).__name__,
                    phase=diagnostic["phase"],
                    ack_status=diagnostic.get("ack_status"),
                )
                raise HomeAssistantError(
                    f"ALPHA3 stopped at {diagnostic['phase']} "
                    f"({type(err).__name__}). No retry; "
                    "inspect the pump and acknowledge."
                ) from None
        await coord.async_request_refresh()

    async def async_set_autonight(self, enabled: bool) -> None:
        """Write the automatic night setback (on or off), or refuse; never retried."""
        if self.locked:
            raise HomeAssistantError("Control locked: inspect the pump, then acknowledge")
        coord = self.coordinator
        data = coord.data or {}
        label = "on" if enabled else "off"
        mode = data.get("control_mode_code")
        if not coord.last_update_success or mode not in MODE_OPTIONS:
            raise HomeAssistantError("No fresh supported pump state")
        if data.get("autonight") not in ("on", "off"):
            raise HomeAssistantError("The night setback status is not known")
        if data["autonight"] == label:
            await coord.async_request_refresh()  # same value: no write
            return
        entry = {
            "kind": "autonight",
            "new_autonight": label,
            "old_autonight": data["autonight"],
            **self._baseline(data),
        }
        diagnostic: dict[str, Any] = {
            "phase": "prepare",
            "set_attempted": False,
            "ack_confirmed": False,
            "step": "autonight",
        }
        self.report = {"success": False, "diagnostic": diagnostic}
        async with self._exclusive():
            try:
                await self._save(True)  # persist BEFORE sending anything
                await self._log_begin(entry)
                result = await run_autonight_step(
                    self._transport(),
                    expected_source=coord.source,
                    enabled=enabled,
                    diagnostic=diagnostic,
                )
                diagnostic["phase"] = "prepare_reconnect"
                result["after_reconnect"] = await verify_autonight_after_disconnect(
                    self._transport(),
                    expected_source=coord.source,
                    mode=result["mode"],
                    enabled=enabled,
                    diagnostic=diagnostic,
                )
                result["disconnect_verified"] = True
                diagnostic["phase"] = "complete"
                await self._save(False)
                self.report.update(success=True, result=result)
                after = result["after_reconnect"]
                new_data = _data_after(
                    after["states"], result["mode"], {k: data.get(k) for k in _CP_DATA_KEYS}
                ) | {"autonight": after["autonight"]}
                self.seen = self._seen_of(new_data)  # our own change is not "external"
                await self._log_end(entry, success=True, **_outcome(diagnostic, result))
                coord.async_set_updated_data(new_data)
            except asyncio.CancelledError:
                self.report["cancelled"] = True
                self.seen = None
                await self._log_end(entry, success=False, cancelled=True, phase=diagnostic["phase"])
                raise
            except Exception as err:
                self.report["error_type"] = type(err).__name__
                self.seen = None  # state unclear: the next poll only sets a new baseline
                await self._log_end(
                    entry,
                    success=False,
                    error_type=type(err).__name__,
                    phase=diagnostic["phase"],
                    ack_status=diagnostic.get("ack_status"),
                )
                raise HomeAssistantError(
                    f"ALPHA3 stopped at {diagnostic['phase']} "
                    f"({type(err).__name__}). No retry; "
                    "inspect the pump and acknowledge."
                ) from None
        await coord.async_request_refresh()

    async def async_acknowledge(self) -> None:
        """Explicit diagnostic button: verify current state with GETs, then unlock.

        Never changes the pump or automatically resends a failed command.
        """
        coord = self.coordinator
        diagnostic = {"phase": "acknowledge"}
        async with self._exclusive():
            try:
                # State 13, 14 or 15 is accepted; the earlier target is irrelevant.
                # Read once, not one attempted connection per guessed mode.
                from .alpha3_modes import read_states, verify_identity

                transport = self._transport()
                try:
                    async with asyncio.timeout(60):
                        await transport.connect()
                        await verify_identity(transport, coord.source)
                        states = await read_states(
                            transport, diagnostic=diagnostic, phase="acknowledge_states"
                        )
                        mode = states["86/8"]["byte_2"]
                        if mode not in MODE_OPTIONS:
                            raise HomeAssistantError("Unsupported current control mode")
                        check_states(states, mode, diagnostic=diagnostic)
                finally:
                    async with asyncio.timeout(5):
                        await transport.disconnect()
                await self._save(False)
                self.seen = None  # the state was verified; start a new baseline
                self.report = {
                    "success": True,
                    "acknowledged": True,
                    "diagnostic": diagnostic,
                }
            except Exception as err:
                self.report = {
                    "success": False,
                    "diagnostic": diagnostic,
                    "error_type": type(err).__name__,
                }
                raise HomeAssistantError(
                    f"ALPHA3 acknowledgement refused ({type(err).__name__})"
                ) from None
        await coord.async_request_refresh()


def _data_after(states: dict[str, Any], mode: int, cp: dict[str, Any]) -> dict[str, Any]:
    """Build the coordinator data after a verified change; no stale telemetry."""
    effective = states["86/8"]
    return {
        "states": states,
        "control_mode_code": mode,
        "operation_mode_code": effective.get("byte_1"),
        "control_source_code": effective.get("byte_0"),
        "effective_setpoint_pa": slot_pressure(mode, effective.get("float_slot_raw")),
        **cp,
    }


_CP_DATA_KEYS = (
    "cp_limit_default_pa",
    "cp_limit_min_pa",
    "cp_limit_max_pa",
    "cp_setpoint_pa",
)


def _differs(old: Any, new: Any) -> bool:
    """Numbers differ by more than half a unit; anything else (the night setback) by value."""
    if isinstance(old, str) or isinstance(new, str):
        return bool(old != new)
    return abs(float(new) - float(old)) > 0.5


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _outcome(diagnostic: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Summarise the verified outcome for the log: raw payloads, no free text."""
    after = result.get("after_reconnect") or {}
    states = after.get("states", after) if "states" in after else after
    summary: dict[str, Any] = {
        "phase": diagnostic["phase"],
        "ack_status": diagnostic.get("ack_status"),
        "states_after": {ref: item["payload_hex"] for ref, item in states.items()},
    }
    if "cp" in after:
        summary["cp_after"] = {ref: item["payload_hex"] for ref, item in after["cp"].items()}
    return summary
