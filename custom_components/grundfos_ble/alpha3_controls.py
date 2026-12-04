"""Opt-in regular controls for the ALPHA3 AUTOADAPT modes 13, 14 and 15.

No automatic SETs: every change follows an explicit Select action. Persistent
locking prevents a timeout/cancellation/restart from silently rearming writes.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from grundfos_ble import BleTransport

from .alpha3_live import Alpha3Coordinator
from .alpha3_modes import (
    CONFIRMATION,
    STEPS,
    check_states,
    run_mode_step,
    verify_after_disconnect,
)

MODE_OPTIONS: dict[int, str] = {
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
        self.store: Store[dict[str, Any]] = Store(
            hass, 1, f"grundfos_ble.alpha3_controls.{entry.entry_id}"
        )
        coordinator.snapshot_options = {"include_states": True}

    async def async_initialize(self) -> None:
        """Load the persistent control lock; stay locked on invalid storage."""
        stored = await self.store.async_load()
        if stored is not None and not isinstance(stored, dict):
            raise HomeAssistantError("Invalid ALPHA3 control lock storage")
        self.locked = False if stored is None else stored.get("locked", True) is not False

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
                coord.async_set_updated_data(
                    {"states": result["after_reconnect"], "control_mode_code": target}
                )
            except asyncio.CancelledError:
                self.report["cancelled"] = True
                raise
            except Exception as err:
                self.report["error_type"] = type(err).__name__
                raise HomeAssistantError(
                    f"ALPHA3 stopped at {diagnostic['phase']} "
                    f"({type(err).__name__}). No retry; "
                    "inspect the pump and acknowledge."
                ) from None
        # Polling is resumed before requesting a fresh complete sensor snapshot.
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
