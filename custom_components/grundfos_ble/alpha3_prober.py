"""Opt-in diagnostic button session: read the candidate objects, nothing else.

One press = one exclusive session: connect, verify exact identity/firmware,
send the allowlisted GETs of alpha3_probe one after another, disconnect. No
SET, no retry, no automatic repetition. Raw replies are stored privately in the
HA Store (and the bereinigte diagnostics); entity attributes only carry the
per-object outcome class.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from grundfos_ble import BleTransport

from .alpha3_live import Alpha3Coordinator
from .alpha3_modes import verify_identity
from .alpha3_probe import PROBES, probe_objects


class Alpha3Prober:
    """Shares the sensor coordinator's pause/idle protocol with the controls."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry[Any], coordinator: Alpha3Coordinator
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.busy = False
        self.report: dict[str, Any] | None = None
        self.results: dict[str, Any] | None = None
        self.store: Store[dict[str, Any]] = Store(
            hass, 1, f"grundfos_ble.alpha3_probe.{entry.entry_id}"
        )

    async def async_initialize(self) -> None:
        """Load the last stored probe evidence, if any."""
        stored = await self.store.async_load()
        if isinstance(stored, dict) and isinstance(stored.get("results"), dict):
            self.results = stored["results"]
            self.report = _report(stored.get("time"), self.results, stored.get("ok"))

    @property
    def diagnostics_data(self) -> dict[str, Any]:
        """Raw replies (no addresses or serials) for the diagnostics download."""
        return {"report": self.report, "results": self.results}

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
        # No await between the check above and the claim below.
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

    async def async_probe(self) -> None:
        """GET-only session; any failure is reported once and never retried."""
        coord = self.coordinator
        phase = "prepare"
        async with self._exclusive():
            try:
                transport = self._transport()
                try:
                    async with asyncio.timeout(120):
                        phase = "connect"
                        await transport.connect()
                        phase = "identity"
                        await verify_identity(transport, coord.source)
                        phase = "probe"
                        results = await probe_objects(transport, PROBES)
                finally:
                    async with asyncio.timeout(5):
                        await transport.disconnect()
                now = datetime.now(UTC).isoformat(timespec="seconds")
                complete = len(results) == len(PROBES) and not any(
                    r["outcome"] == "stopped" for r in results.values()
                )
                # Persist the raw evidence before reporting success.
                await self.store.async_save({"time": now, "ok": complete, "results": results})
                self.results = results
                self.report = _report(now, results, complete)
            except asyncio.CancelledError:
                raise
            except Exception as err:
                self.report = {
                    "ok": False,
                    "phase": phase,
                    "error_type": type(err).__name__,
                }
                raise HomeAssistantError(
                    f"ALPHA3 probe stopped at {phase} ({type(err).__name__}); "
                    "nothing was written and nothing is retried."
                ) from None
        await coord.async_request_refresh()


def _report(time: str | None, results: dict[str, Any], ok: bool | None) -> dict[str, Any]:
    return {
        "ok": ok,
        "time": time,
        "outcomes": {key: value["outcome"] for key, value in results.items()},
    }
