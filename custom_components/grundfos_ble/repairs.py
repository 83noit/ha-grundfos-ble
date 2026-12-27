"""Repairs: turn a data-collection entry into a normal one once the pump is supported.

The proxy that paired for data collection still holds the bond, so no button press is needed:
the fix connects, reads the identity, probes the optional objects and rewrites the entry, which
then reloads with its sensors. If the bond is gone, the user is sent to Reconfigure instead.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from grundfos_ble import (
    BleTransport,
    GrundfosError,
    GrundfosPump,
    PairingRequired,
    Recorder,
)

from .config_flow import capture_lines, supported_entry_data
from .const import CONF_CAPABILITIES, CONF_COLLECT_ONLY
from .coordinator import GrundfosConfigEntry
from .radio import Purpose, async_get_radio, reach_of
from .redact import redact_address, scrub, scrub_scanners

_LOGGER = logging.getLogger(__name__)


class NowSupportedFlow(RepairsFlow):
    """Read a pump that became supported and make its entry a normal one."""

    def __init__(self, entry: GrundfosConfigEntry) -> None:
        """Remember the entry to convert."""
        self._entry = entry
        self._source: str | None = None

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> RepairsFlowResult:
        """Start at the confirmation."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Explain, then connect and convert; show why when that fails."""
        errors: dict[str, str] = {}
        placeholders = {"name": self._entry.title, "reason": ""}
        if user_input is not None:
            try:
                reach = reach_of(self.hass, self._entry.data[CONF_ADDRESS])
                async with async_get_radio(self.hass).turn(Purpose.CHANGE, reach):
                    data = await self._async_read()
            except PairingRequired as err:
                self._log_failure(err)
                errors["base"] = "needs_pairing"
            except (GrundfosError, TimeoutError) as err:
                self._log_failure(err)
                errors["base"] = "cannot_connect"
                placeholders["reason"] = scrub(str(err)) or type(err).__name__
            else:
                if data is None:
                    errors["base"] = "still_unsupported"
                else:
                    self.hass.config_entries.async_update_entry(
                        self._entry, data={**self._entry.data, **data}
                    )
                    self.hass.config_entries.async_schedule_reload(self._entry.entry_id)
                    return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="confirm", errors=errors, description_placeholders=placeholders
        )

    def _log_failure(self, err: BaseException) -> None:
        """Say in the log why the fix failed and through which adapter or proxy."""
        _LOGGER.warning(
            "Could not read %s to convert it: %s (via %s)",
            redact_address(self._entry.data[CONF_ADDRESS]),
            scrub_scanners(self.hass, str(err)) or type(err).__name__,
            scrub_scanners(self.hass, self._source) or "no adapter or proxy",
        )

    async def _async_read(self) -> dict[str, Any] | None:
        """Connect with the existing bond, read and probe; None if the pump is still unknown.

        No button is pressed here, so the connection gets a poll's time and attempts, not the
        pairing step's short window.
        """
        address: str = self._entry.data[CONF_ADDRESS]
        self._source = None
        heard = [
            f"{scrub_scanners(self.hass, d.scanner.source)} "
            f"({'connectable' if d.scanner.connectable else 'passive'}, {d.advertisement.rssi} dBm)"
            for d in bluetooth.async_scanner_devices_by_address(
                self.hass, address, connectable=False
            )
        ]
        _LOGGER.debug(
            "Converting %s; heard by: %s", redact_address(address), ", ".join(heard) or "nobody"
        )
        device = bluetooth.async_ble_device_from_address(self.hass, address, connectable=True)
        if device is None:
            raise GrundfosError("no Bluetooth proxy that can connect hears the pump")
        transport = BleTransport(
            device,
            name=self._entry.title,
            device_callback=lambda: bluetooth.async_ble_device_from_address(
                self.hass, address, connectable=True
            ),
        )
        recorder = Recorder(transport)
        pump = GrundfosPump(recorder)
        try:
            try:
                await recorder.connect()
            finally:
                self._source = transport.last_source
            _LOGGER.debug(
                "Connected to %s via %s",
                redact_address(address),
                scrub_scanners(self.hass, self._source),
            )
            recorder.recording = False  # the serial and the owner's name stay out
            identity = await pump.read_identity()
            if identity.profile is None:
                return None
            recorder.recording = True
            recorder.label = "probe"
            probe = await pump.probe_capabilities()
        finally:
            await recorder.disconnect()
        lines = capture_lines(identity, recorder)
        source = transport.last_source or "unknown"
        stored = self._entry.data.get(CONF_CAPABILITIES)
        return {
            CONF_COLLECT_ONLY: False,
            **supported_entry_data(identity, probe, address, source, stored, lines),
        }


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    """Create the flow for a fixable issue: only "now supported" is fixable."""
    entry_id = str((data or {}).get("entry_id"))
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None:
        raise ValueError(f"no config entry for issue {issue_id}")
    return NowSupportedFlow(entry)
