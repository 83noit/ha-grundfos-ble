"""Config flow: discover the pump, pair it inside the button window, probe what it offers.

Pairing is the whole difficulty. The pump accepts SMP pairing only for about three seconds
after its Bluetooth button is pressed, which it signals with a flag in its advertisement.
The ``pair`` progress step waits for that flag, connects at once through whichever proxy
Home Assistant picks (the strongest; the caller cannot choose), pairs, and uses the same
connection to read the identity and probe the optional objects. A press that doesn't lead to a
paired connection isn't the end: the step waits for the next one until its time is up. The same
step serves reauthentication (the bond was lost) and reconfiguration (re-pair on demand after
moving a proxy).
A local BlueZ adapter is made to forget its bond only when the pump refuses it inside a fresh
button window, so an abandoned flow never strands an adapter that still had a working bond.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
import logging
import time
from typing import Any

from bleak.exc import BleakError
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util
import probatio

from grundfos_ble import (
    GRUNDFOS_SERVICE_UUID,
    BleTransport,
    Capture,
    ConnectionLost,
    GrundfosError,
    GrundfosPump,
    Identity,
    PairingRequired,
    PairingUnsupported,
    ProbeResult,
    Recorder,
    RequestTimeout,
    parse_advertisement,
    profile_for,
    record_capture,
    remove_bluez_bond,
)

from .const import (
    CAP_AUTONIGHT,
    CAP_MAX_FLOW_LIMITER,
    CAP_MIN_FLOW_LIMITER,
    CAP_OPERATION,
    CAPTURE_TIMEOUT,
    CONF_BLE_SOFTWARE_VERSION,
    CONF_CAPABILITIES,
    CONF_CAPTURE,
    CONF_COLLECT_ONLY,
    CONF_FAMILY,
    CONF_MODEL,
    CONF_PAIRED_AT,
    CONF_PAIRED_SOURCE,
    CONF_SERIAL_NUMBER,
    CONF_SOFTWARE_VERSION,
    CONF_TYPE,
    CONF_UNIT_NAME,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    OPT_ALLOW_AUTONIGHT,
    OPT_ALLOW_CONTROL,
    OPT_ALLOW_FLOW_LIMITERS,
    OPT_ALLOW_STOP,
    OPT_MINIMUMS,
    OPT_MODES,
    OPT_SCAN_INTERVAL,
    PAIR_CONNECT_TIMEOUT,
    RETRY_PAUSE,
)
from .control import ControlFacts, may_start_and_stop, mode_name
from .coordinator import GrundfosCoordinator
from .press import PressWatch
from .radio import async_get_radio, reach_of
from .redact import redact_address, scrub

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class PairOutcome:
    """What the pairing task found out."""

    error: str | None = None
    placeholders: dict[str, str] = field(default_factory=dict)
    data: dict[str, Any] = field(default_factory=dict)
    name: str | None = None
    press_again: bool = False
    """The pump wasn't paired, and another press may do better."""


def _is_grundfos(service_info: BluetoothServiceInfoBleak) -> bool:
    advertisement = parse_advertisement(service_info.service_data.get(GRUNDFOS_SERVICE_UUID, b""))
    return (
        advertisement is not None
        and profile_for(advertisement.family, advertisement.type) is not None
    )


async def _async_capture(pump: GrundfosPump, recorder: Recorder) -> ProbeResult | None:
    """Record everything an unsupported pump answers, for at most CAPTURE_TIMEOUT seconds.

    A pump that keeps the link but never answers would otherwise hold the pairing screen for
    one request timeout per object. Whatever was recorded before the limit is kept.
    """
    try:
        async with asyncio.timeout(CAPTURE_TIMEOUT):
            return (await record_capture(pump, recorder)).probe
    except TimeoutError:
        _LOGGER.info(
            "Capture stopped after %.0f s with %d exchanges",
            CAPTURE_TIMEOUT,
            len(recorder.exchanges),
        )
        return None


def capture_lines(identity: Identity, recorder: Recorder) -> list[str]:
    """Render the recorder's exchanges in the fixture format, as the entry stores them."""
    stamp = dt_util.now().isoformat(timespec="seconds")
    header = (
        f"Recorded from {identity.model or 'a Grundfos pump'} (family {identity.family}, type "
        f"{identity.type}) on {stamp} by Home Assistant."
    )
    return Capture(identity, {}, None, tuple(recorder.exchanges)).fixture_lines(header)


def _connectable_scanners(hass: HomeAssistant, address: str) -> list[str]:
    return [
        f"{device.scanner.name} ({device.advertisement.rssi} dBm)"
        for device in bluetooth.async_scanner_devices_by_address(hass, address, connectable=True)
    ]


def _passive_scanners(hass: HomeAssistant, address: str) -> list[str]:
    return [
        f"{device.scanner.name} ({device.advertisement.rssi} dBm)"
        for device in bluetooth.async_scanner_devices_by_address(hass, address, connectable=False)
        if not device.scanner.connectable
    ]


def _capabilities(probe: ProbeResult, stored: list[str] | None) -> list[str]:
    """Return what the pump offers: on re-pairing, what it had unless it now denies it.

    An object that merely got no answer during the probe (silence, a CRC error) stays.
    """
    kept = set(stored or ()) - probe.denied
    return sorted(kept | probe.supported)


def supported_entry_data(
    identity: Identity,
    probe: ProbeResult,
    address: str,
    source: str,
    stored: list[str] | None,
    capture: list[str],
) -> dict[str, Any]:
    """Entry data for a pump this integration reads, from its identity and probe."""
    assert identity.profile is not None
    return {
        CONF_CAPTURE: capture,
        CONF_ADDRESS: address,
        CONF_FAMILY: identity.family,
        CONF_TYPE: identity.type,
        CONF_MODEL: identity.model or identity.profile.name,
        CONF_SERIAL_NUMBER: identity.serial_number,
        CONF_SOFTWARE_VERSION: identity.software_version,
        CONF_BLE_SOFTWARE_VERSION: identity.ble_software_version,
        CONF_UNIT_NAME: identity.unit_name,
        CONF_CAPABILITIES: _capabilities(probe, stored),
        CONF_PAIRED_SOURCE: source,
        CONF_PAIRED_AT: dt_util.utcnow().isoformat(),
    }


def _likely_path(hass: HomeAssistant, address: str) -> str | None:
    """Return the proxy habluetooth will most likely use: the strongest connectable one."""
    devices = bluetooth.async_scanner_devices_by_address(hass, address, connectable=True)
    if not devices:
        return None
    best = max(devices, key=lambda device: device.advertisement.rssi or -127)
    return str(best.scanner.source)


class GrundfosConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle discovery, pairing, reauth and reconfigure."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise flow state."""
        self._address: str | None = None
        self._name: str | None = None
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}
        self._pair_task: asyncio.Task[PairOutcome] | None = None
        self._outcome: PairOutcome | None = None
        self._entry: ConfigEntry | None = None
        self._collect = False
        """True when the user chose to add an unsupported pump for data collection."""
        self._unsupported: set[str] = set()

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> GrundfosOptionsFlow:
        """Return the options flow."""
        return GrundfosOptionsFlow()

    # -- discovery -----------------------------------------------------------------------------

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a pump found by the Bluetooth integration."""
        advertisement = parse_advertisement(
            discovery_info.service_data.get(GRUNDFOS_SERVICE_UUID, b"")
        )
        if advertisement is None:
            return self.async_abort(reason="not_supported")
        if profile_for(advertisement.family, advertisement.type) is None:
            return self.async_abort(
                reason="unsupported_model",
                description_placeholders={
                    "family": str(advertisement.family),
                    "type": str(advertisement.type),
                },
            )
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._address = discovery_info.address
        self._name = discovery_info.name or discovery_info.address
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_bluetooth_confirm()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Let the user pick a discovered pump."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            info = self._discovered[address]
            self._address = address
            self._name = info.name or address
            self.context["title_placeholders"] = {"name": self._name}
            if address in self._unsupported:
                self._collect = True
                return await self.async_step_collect_confirm()
            return await self.async_step_bluetooth_confirm()

        current = self._async_current_ids(include_ignore=False)
        labels: dict[str, str] = {}
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
            if info.address in current:
                continue
            advertisement = parse_advertisement(info.service_data.get(GRUNDFOS_SERVICE_UUID, b""))
            if advertisement is None:
                continue
            self._discovered[info.address] = info
            label = f"{info.name or info.address} ({info.address})"
            if profile_for(advertisement.family, advertisement.type) is None:
                # Offered for data collection; a discovery flow would abort unseen instead.
                self._unsupported.add(info.address)
                label += (
                    f", not supported yet (family {advertisement.family}, "
                    f"type {advertisement.type}): add it to collect data"
                )
            labels[info.address] = label
        if not labels:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema({probatio.Required(CONF_ADDRESS): probatio.In(labels)}),
        )

    async def async_step_collect_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Explain what adding an unsupported pump does before pairing with it."""
        if user_input is not None:
            return await self.async_step_bluetooth_confirm()
        return self.async_show_form(
            step_id="collect_confirm",
            description_placeholders={"name": self._name or self._address or ""},
        )

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Explain the button press; refuse to start without a connectable proxy."""
        assert self._address is not None
        errors: dict[str, str] = {}
        connectable = _connectable_scanners(self.hass, self._address)
        if not connectable:
            errors["base"] = "no_connectable_proxy"
        elif user_input is not None:
            return await self.async_step_pair()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            errors=errors,
            description_placeholders={
                "name": self._name or self._address,
                "address": self._address,
                "connectable": ", ".join(connectable) or "none",
                "passive": ", ".join(_passive_scanners(self.hass, self._address)) or "none",
            },
        )

    # -- pairing -------------------------------------------------------------------------------

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Wait for the button, connect, pair and probe, as a progress step."""
        assert self._address is not None
        if self._pair_task is None:
            self._pair_task = self.hass.async_create_task(
                self._async_pair(self._address), eager_start=False
            )
        if not self._pair_task.done():
            return self.async_show_progress(
                step_id="pair",
                progress_action="pair",
                progress_task=self._pair_task,
                description_placeholders={"name": self._name or self._address},
            )
        self._outcome = self._pair_task.result()
        self._pair_task = None
        return self.async_show_progress_done(next_step_id="pair_done")

    async def async_step_pair_done(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create or update the entry, or show why pairing failed."""
        assert self._outcome is not None
        outcome = self._outcome
        if outcome.error is not None:
            return self.async_show_form(
                step_id="pair_failed",
                errors={"base": outcome.error},
                description_placeholders={"name": self._name or "", **outcome.placeholders},
            )
        if self._entry is not None:
            reason = "reauth_successful" if self.source == "reauth" else "reconfigure_successful"
            return self.async_update_reload_and_abort(
                self._entry, data_updates=outcome.data, reason=reason
            )
        title = outcome.name or self._name or self._address or "Grundfos pump"
        return self.async_create_entry(title=title, data=outcome.data)

    async def async_step_pair_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Run the pairing step again at the user's request."""
        return await self.async_step_pair()

    async def _async_pair(self, address: str) -> PairOutcome:
        """Run the pairing task and report through the outcome.

        Polling of this pump, and of others within reach of the same radios, is held off.
        """
        coordinator: GrundfosCoordinator | None = None
        try:
            # A data-collection entry loads without a coordinator: there is no polling to hold.
            if self._entry is not None and self._entry.state is ConfigEntryState.LOADED:
                runtime = getattr(self._entry, "runtime_data", None)
                if isinstance(runtime, GrundfosCoordinator):
                    coordinator = runtime
                    coordinator.pause_polling()
                    if not await coordinator.async_wait_idle():
                        return PairOutcome(error="pump_busy")
            with async_get_radio(self.hass).pairing(reach_of(self.hass, address)):
                return await self._async_wait_and_pair(address)
        except Exception:
            _LOGGER.exception("Unexpected error while pairing with %s", redact_address(address))
            return PairOutcome(error="unknown")
        finally:
            if coordinator is not None:
                coordinator.resume_polling()

    async def _async_wait_and_pair(self, address: str) -> PairOutcome:
        """Try to pair at every press of the button until it works or the time is up.

        An error that no press can help with ends it at once. When the time is up, the last failure
        says more than "no press".
        """
        outcome = PairOutcome(error="button_timeout")
        async with PressWatch(self.hass, address) as watch:
            try:
                while True:
                    await watch.async_wait()
                    outcome = await self._async_pair_once(address, watch)
                    if not outcome.press_again:
                        return outcome
                    _LOGGER.debug("Not paired (%s); waiting for another press", outcome.error)
                    await asyncio.sleep(RETRY_PAUSE)
            except TimeoutError:
                return outcome

    async def _async_pair_once(self, address: str, watch: PressWatch) -> PairOutcome:
        """Connect and pair, then read the identity and probe."""
        device = bluetooth.async_ble_device_from_address(self.hass, address, connectable=True)
        if device is None:
            return PairOutcome(error="no_connectable_proxy")
        transport = BleTransport(
            device,
            name=self._name,
            max_attempts=1,
            connect_timeout=PAIR_CONNECT_TIMEOUT,
            pairing=True,
            device_callback=lambda: bluetooth.async_ble_device_from_address(
                self.hass, address, connectable=True
            ),
        )
        recorder = Recorder(transport)
        pump = GrundfosPump(recorder)
        started = time.monotonic()
        paired = False

        def source() -> str:
            return transport.last_source or _likely_path(self.hass, address) or "unknown"

        def logged() -> str:
            """Return the path for the log, its address shortened to the last two bytes."""
            return redact_address(transport.last_source or _likely_path(self.hass, address))

        def missed() -> PairOutcome:
            return PairOutcome(
                press_again=True,
                error="window_missed",
                placeholders={"source": source(), "seconds": f"{time.monotonic() - started:.1f}"},
            )

        try:
            try:
                await self._async_connect_for_pairing(transport, address, watch)
            except PairingRequired as err:
                _LOGGER.debug(
                    "Pairing refused via %s after %.1fs: %s",
                    logged(),
                    time.monotonic() - started,
                    scrub(str(err)),
                )
                return missed()
            except (ConnectionLost, RequestTimeout) as err:
                _LOGGER.debug("No encrypted link via %s: %s", logged(), scrub(str(err)))
                return missed()
            paired = True
            connect_seconds = time.monotonic() - started
            # Paired: from here a timeout is the pump not answering, not a missed window. One
            # more try on a fresh link (with the new bond) before giving up.
            for final_try in (False, True):
                recorder.exchanges.clear()
                try:
                    recorder.recording = False  # the serial and the owner's name stay out
                    identity = await pump.read_identity()
                    if identity.profile is None and self._collect:
                        probe = await _async_capture(pump, recorder)
                    else:
                        recorder.recording = True
                        recorder.label = "probe"
                        probe = await pump.probe_capabilities()
                    break
                except (ConnectionLost, RequestTimeout) as err:
                    _LOGGER.debug("Paired via %s but no answer: %s", logged(), scrub(str(err)))
                    if final_try:
                        return PairOutcome(
                            error="cannot_connect",
                            placeholders={
                                "source": source(),
                                "reason": f"the pump paired but did not answer ({err})",
                            },
                        )
                    await transport.disconnect()
                    await transport.connect()
        except (GrundfosError, TimeoutError) as err:
            _LOGGER.debug("Pairing connection failed via %s: %s", logged(), scrub(str(err)))
            return PairOutcome(
                press_again=not paired and not isinstance(err, PairingUnsupported),
                error="cannot_connect",
                placeholders={"source": source(), "reason": str(err) or type(err).__name__},
            )
        finally:
            await transport.disconnect()

        lines = capture_lines(identity, recorder)
        if identity.profile is None:
            if not self._collect:
                return PairOutcome(
                    error="unsupported_model",
                    placeholders={"family": str(identity.family), "type": str(identity.type)},
                )
            _LOGGER.info(
                "Paired with %s via %s for data collection (family %s, type %s); %d exchanges",
                redact_address(address),
                logged(),
                identity.family,
                identity.type,
                len(recorder.exchanges),
            )
            return PairOutcome(
                name=self._name,
                data={
                    CONF_ADDRESS: address,
                    CONF_COLLECT_ONLY: True,
                    CONF_FAMILY: identity.family,
                    CONF_TYPE: identity.type,
                    CONF_MODEL: identity.model
                    or f"Grundfos family {identity.family} type {identity.type}",
                    CONF_SOFTWARE_VERSION: identity.software_version,
                    CONF_BLE_SOFTWARE_VERSION: identity.ble_software_version,
                    CONF_CAPTURE: lines,
                    CONF_PAIRED_SOURCE: source(),
                    CONF_PAIRED_AT: dt_util.utcnow().isoformat(),
                },
            )
        assert probe is not None  # only a collect-only capture can end without a probe
        _LOGGER.info(
            "Paired with %s via %s in %.1fs; optional objects: %s",
            redact_address(address),
            logged(),
            connect_seconds,
            ", ".join(sorted(probe.supported)) or "none",
        )
        for key, reason in probe.errors.items():
            _LOGGER.debug("Object %s not available: %s", key, reason)
        stored = None if self._entry is None else self._entry.data.get(CONF_CAPABILITIES)
        data = supported_entry_data(identity, probe, address, source(), stored, lines)
        return PairOutcome(
            name=identity.unit_name or self._name,
            data={CONF_COLLECT_ONLY: False, **data} if self._collect else data,
        )

    async def _async_connect_for_pairing(
        self, transport: BleTransport, address: str, watch: PressWatch
    ) -> None:
        """Connect and pair, first with whatever bond the adapter holds.

        A local BlueZ adapter whose bond the pump dropped reconnects with the old keys and never
        pairs. Only when the pump refuses it while the button window is still open is the
        adapter's bond removed and the connection tried once more; removing it earlier would
        strand the adapter if the user never pressed the button.

        A flag that was never off can't tell a press, and a working bond can be refused now and
        then, so without a press that was seen to happen the bond is left alone.
        """
        try:
            await transport.connect()
        except PairingRequired:
            if not watch.window_open:
                raise
            removed = False
            for scanner_device in bluetooth.async_scanner_devices_by_address(
                self.hass, address, connectable=True
            ):
                removed |= await remove_bluez_bond(scanner_device.ble_device)
            if not removed:
                raise
            _LOGGER.debug(
                "Removed a stale BlueZ bond for %s; pairing again", redact_address(address)
            )
            await transport.connect()

    # -- reauth and reconfigure ----------------------------------------------------------------

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start re-pairing after the pump refused encryption (no usable bond)."""
        self._entry = self._get_reauth_entry()
        self._address = self._entry.data[CONF_ADDRESS]
        self._collect = bool(self._entry.data.get(CONF_COLLECT_ONLY))
        self._name = self._entry.title
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Check the pump is in range, then run the pairing step."""
        return await self._async_step_repair("reauth_confirm", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Re-pair on demand (for example after moving the proxy)."""
        if self._entry is None:
            self._entry = self._get_reconfigure_entry()
            self._address = self._entry.data[CONF_ADDRESS]
            self._collect = bool(self._entry.data.get(CONF_COLLECT_ONLY))
            self._name = self._entry.title
        return await self._async_step_repair("reconfigure", user_input)

    async def _async_step_repair(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        assert self._address is not None
        errors: dict[str, str] = {}
        if bluetooth.async_last_service_info(self.hass, self._address, connectable=False) is None:
            errors["base"] = "no_longer_in_range"
        elif not _connectable_scanners(self.hass, self._address):
            errors["base"] = "no_connectable_proxy"
        elif user_input is not None:
            return await self.async_step_pair()
        return self.async_show_form(
            step_id=step_id,
            errors=errors,
            description_placeholders={
                "name": self._name or self._address,
                "connectable": ", ".join(_connectable_scanners(self.hass, self._address)) or "none",
            },
        )


class GrundfosOptionsFlow(OptionsFlowWithReload):
    """Poll interval, and what Home Assistant may change on the pump (nothing by default)."""

    def __init__(self) -> None:
        """Initialise flow state."""
        self._options: dict[str, Any] = {}
        self._facts: ControlFacts | None = None

    def _may_offer_control(self) -> bool:
        """Offer control for a pump this release writes to, or one still to be identified."""
        data = self.config_entry.data
        if data.get(CONF_COLLECT_ONLY):
            return False
        family, type_ = data.get(CONF_FAMILY), data.get(CONF_TYPE)
        if family is None or type_ is None:
            return True
        profile = profile_for(family, type_)
        return profile is not None and profile.writes_enabled

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Set the poll interval and whether control is allowed at all."""
        errors: dict[str, str] = {}
        current: Mapping[str, Any] = user_input or self.config_entry.options
        if user_input is not None:
            if not user_input.get(OPT_ALLOW_CONTROL):
                return self.async_create_entry(
                    data={OPT_SCAN_INTERVAL: user_input[OPT_SCAN_INTERVAL]}
                )
            error = await self._async_read_facts()
            if error is None:
                self._options = dict(user_input)
                return await self.async_step_control()
            errors["base"] = error
        fields: dict[Any, Any] = {
            probatio.Required(
                OPT_SCAN_INTERVAL,
                default=current.get(OPT_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=MIN_SCAN_INTERVAL,
                    max=MAX_SCAN_INTERVAL,
                    step=5,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.SLIDER,
                )
            )
        }
        if self._may_offer_control():
            allowed = bool(current.get(OPT_ALLOW_CONTROL))
            fields[probatio.Required(OPT_ALLOW_CONTROL, default=allowed)] = (
                selector.BooleanSelector()
            )
        return self.async_show_form(
            step_id="init", data_schema=probatio.Schema(fields), errors=errors
        )

    async def _async_read_facts(self) -> str | None:
        """Ask the pump what it is and what it accepts; return an error key when it can't be."""
        entry = self.config_entry
        coordinator = getattr(entry, "runtime_data", None)
        if entry.state is not ConfigEntryState.LOADED or not isinstance(
            coordinator, GrundfosCoordinator
        ):
            return "cannot_read_pump"
        try:
            facts = await coordinator.async_read_control_facts()
        except (GrundfosError, BleakError, TimeoutError) as err:
            _LOGGER.warning("Could not read the pump for its control options: %s", scrub(str(err)))
            return "cannot_read_pump"
        if facts is None:
            return "control_not_supported"
        known = (entry.data.get(CONF_FAMILY), entry.data.get(CONF_TYPE))
        if None in known:  # paired before 0.5.0b3
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_FAMILY: facts.family, CONF_TYPE: facts.type}
            )
        elif known != (facts.family, facts.type):
            return "other_pump"
        if not facts.profile.writes_enabled:
            return "control_not_supported"
        capabilities = entry.data.get(CONF_CAPABILITIES, ())
        if CAP_OPERATION not in capabilities:  # it didn't answer when the pump was paired
            self.hass.config_entries.async_update_entry(
                entry,
                data={**entry.data, CONF_CAPABILITIES: sorted({*capabilities, CAP_OPERATION})},
            )
        self._facts = facts
        return None

    async def async_step_control(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the control modes and the other settings Home Assistant may change."""
        assert self._facts is not None
        if user_input is not None:
            self._options.update(user_input)
            return await self.async_step_minimums()
        controls = self._facts.profile.controls
        modes = [
            mode_name(mode)
            for mode, control in controls.modes.items()
            if control.setpoint is None or mode in self._facts.ranges
        ]
        stored = self.config_entry.options
        fields: dict[Any, Any] = {
            probatio.Required(
                OPT_MODES, default=[m for m in stored.get(OPT_MODES, []) if m in modes]
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=modes,
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                    translation_key="control_mode",
                )
            )
        }
        capabilities = self.config_entry.data.get(CONF_CAPABILITIES, ())
        for option, offered in (
            (
                OPT_ALLOW_FLOW_LIMITERS,
                controls.flow_limiters
                and CAP_MAX_FLOW_LIMITER in capabilities
                and CAP_MIN_FLOW_LIMITER in capabilities,
            ),
            (OPT_ALLOW_AUTONIGHT, controls.autonight and CAP_AUTONIGHT in capabilities),
            (OPT_ALLOW_STOP, may_start_and_stop(self._facts.profile)),
        ):
            if offered:
                fields[probatio.Required(option, default=bool(stored.get(option)))] = (
                    selector.BooleanSelector()
                )
        return self.async_show_form(step_id="control", data_schema=probatio.Schema(fields))

    async def async_step_minimums(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the lowest setpoint of each chosen mode that has one; there is no default."""
        assert self._facts is not None
        ranges = {
            mode_name(mode): found
            for mode, found in self._facts.ranges.items()
            if mode_name(mode) in self._options[OPT_MODES]
        }
        if user_input is not None or not ranges:
            return self.async_create_entry(data={**self._options, OPT_MINIMUMS: user_input or {}})
        stored = self.config_entry.options.get(OPT_MINIMUMS, {})
        fields: dict[Any, Any] = {}
        placeholders: dict[str, str] = {}
        for name, found in ranges.items():
            low, high = found.field_range
            now = "?" if found.stored is None else f"{found.stored:.4g}"
            placeholders[name] = f"{low:g} - {high:g} {found.unit} ({now} {found.unit})"
            chosen = stored.get(name)
            keep = chosen is not None and low <= chosen <= high
            key = probatio.Required(name, default=chosen) if keep else probatio.Required(name)
            fields[key] = selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=low,
                    max=high,
                    step=found.step,
                    unit_of_measurement=found.unit,
                    mode=selector.NumberSelectorMode.BOX,
                )
            )
        return self.async_show_form(
            step_id="minimums",
            data_schema=probatio.Schema(fields),
            description_placeholders=placeholders,
        )
