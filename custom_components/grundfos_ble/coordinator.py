"""Polling coordinator: connect per poll, only while the pump is advertising."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
import contextlib
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import time

from bleak.exc import BleakError
from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothChange,
    BluetoothReachabilityIntent,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.components.bluetooth.active_update_coordinator import (
    ActiveBluetoothDataUpdateCoordinator,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import CALLBACK_TYPE, CoreState, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from grundfos_ble import (
    GRUNDFOS_SERVICE_UUID,
    Advertisement,
    BleTransport,
    ConnectionLost,
    ControlMode,
    Faults,
    FlowLimiter,
    GrundfosConnectionError,
    GrundfosError,
    GrundfosPump,
    Measurements,
    NotSupported,
    ObjectVersionError,
    OperationMode,
    OperationState,
    PairingRequired,
    PairingUnsupported,
    ProtocolError,
    RequestTimeout,
    Statistics,
    Temperatures,
    UserSetpoint,
    WriteFailed,
    WriteOutcome,
    WritePermissions,
    WriteRefused,
    WriteResult,
    parse_advertisement,
)

# Not exported from the package root; the exact version pin in manifest.json keeps them stable.
from grundfos_ble.pump import decode_measurements
from grundfos_ble.registry import alpha2go
from grundfos_ble.registry.alpha2go import StringId
from grundfos_ble.registry.base import Profile

from .const import (
    ADVERT_STALE_SECONDS,
    BUTTON_HOLD,
    CAP_ALARMS,
    CAP_AUTONIGHT,
    CAP_ENERGY,
    CAP_MAX_FLOW_LIMITER,
    CAP_MIN_FLOW_LIMITER,
    CAP_OPERATION,
    CAP_STATISTICS,
    CAP_TEMPERATURES,
    CAP_WARNINGS,
    CONF_BLE_SOFTWARE_VERSION,
    CONF_CAPABILITIES,
    CONF_FAMILY,
    CONF_MODEL,
    CONF_PAIRED_AT,
    CONF_PAIRED_SOURCE,
    CONF_SERIAL_NUMBER,
    CONF_SOFTWARE_VERSION,
    CONF_TYPE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    FAILURES_BEFORE_UNAVAILABLE,
    FORGETFUL_PROXY_WINDOW,
    ISSUE_BELOW_MINIMUM,
    ISSUE_PROXY_CANNOT_PAIR,
    ISSUE_PROXY_FORGETS_BOND,
    ISSUE_RUNS_NOT_COUNTED,
    ISSUE_STOPPED,
    ISSUE_STOPPED_NO_START,
    ISSUE_UNKNOWN_DATA_VERSION,
    ISSUE_UNREACHABLE,
    LINK_TIMEOUT,
    MAX_PAIRING_FAILURES,
    MAX_SILENT_BACKOFF,
    OPT_ALLOW_CONTROL,
    OPT_SCAN_INTERVAL,
    OUTAGE_ISSUE_AFTER,
    POLL_ADVERT_MAX_AGE,
    POLL_TIMEOUT,
    READ_BACK_TIMEOUT,
    REAUTH_BACKOFF,
    REFUSAL_PERIOD,
    REPORTING_URL,
    RETRY_PAUSE,
    SAVED_TIME_TOLERANCE,
    SOFTWARE_CHECK_INTERVAL,
    SOFTWARE_CHECK_RETRY,
    SOFTWARE_CHECK_TIMEOUT,
    SWITCHED_PUMPS_URL,
    UNCOUNTED_RUNS_BEFORE_ISSUE,
    WRITE_TIMEOUT,
)
from .control import (
    ControlFacts,
    SetpointRange,
    holds_write,
    mode_name,
    permissions_from,
    read_limiter_range,
    read_setpoint_ranges,
    refusal,
    runs_above_minimum,
    show_setpoint,
)
from .radio import Purpose, Turn, async_get_radio, reach_of
from .redact import redact_address, scrub, scrub_scanners

type GrundfosConfigEntry = ConfigEntry[GrundfosCoordinator]

POLL_TICK = timedelta(seconds=5)
"""How often the coordinator checks whether a poll is due.

The pump's advertisement is identical every time and habluetooth filters same-payload
adverts before callbacks, so adverts alone cannot pace the polling.
"""


@dataclass(slots=True)
class PumpData:
    """Everything one poll produced. None means not read (unsupported or failed) on that poll.

    Optional values are never carried over from an earlier poll: what a poll could not read is
    None, and ``read`` names the capabilities it did read.
    """

    measurements: Measurements | None = None
    operation: OperationState | None = None
    faults: Faults | None = None
    autonight: bool | None = None
    max_limiter: FlowLimiter | None = None
    min_limiter: FlowLimiter | None = None
    statistics: Statistics | None = None
    temperatures: Temperatures | None = None
    energy_kwh: float | None = None
    stored_setpoint: UserSetpoint | None = None
    """The setpoint saved for the running mode; diagnostics only, for comparison with operation."""
    polled_at: float | None = None
    """time.monotonic() of the successful poll."""
    read: frozenset[str] = frozenset()
    """The optional capabilities this poll read."""


@dataclass(slots=True)
class _Change:
    """One change to the pump and how far it got."""

    send: Callable[[GrundfosPump], Awaitable[WriteResult]]
    mode: ControlMode | None
    starts: bool
    pump: GrundfosPump | None = None
    """The pump it was tried on, once that is known to be the right one."""
    maybe_sent: bool = False
    deadline: float | None = None


@callback
def async_close_unless_ignored(hass: HomeAssistant, issue_id: str) -> None:
    """Close a notice, but keep one its owner ignored: deleting it forgets that they did."""
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    if issue is not None and issue.dismissed_version is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


class GrundfosCoordinator(ActiveBluetoothDataUpdateCoordinator[PumpData]):
    """Polls the pump over one short BLE connection whenever it is advertising and due."""

    def __init__(
        self, hass: HomeAssistant, logger: logging.Logger, entry: GrundfosConfigEntry
    ) -> None:
        """Set up the coordinator for ``entry``."""
        self.entry = entry
        address: str = entry.data[CONF_ADDRESS]
        super().__init__(
            hass=hass,
            logger=logger,
            address=address,
            mode=BluetoothScanningMode.ACTIVE,
            needs_poll_method=self._needs_poll,
            poll_method=self._async_poll_pump,
            connectable=True,
        )
        self.data = PumpData()
        self.capabilities: frozenset[str] = frozenset(entry.data.get(CONF_CAPABILITIES, ()))
        family, type_ = entry.data.get(CONF_FAMILY), entry.data.get(CONF_TYPE)
        found = None if family is None or type_ is None else alpha2go.profile_for(family, type_)
        # Entries paired before 0.5.0b3 hold no family and type; all of them are an ALPHA2 GO
        # or an ALPHA HWR, which read the same objects.
        self.profile: Profile = found or alpha2go.ALPHA2_GO
        # Reading an ALPHA HWR as an ALPHA2 GO is harmless and writing to it as one is not, so an
        # entry that doesn't say which pump it is allows nothing. Turning control on finds out.
        self.permissions = (
            WritePermissions()
            if found is None or not self.has(CAP_OPERATION)
            else permissions_from(entry.options, found)
        )
        self.control_allowed = bool(
            found is not None
            and found.writes_enabled
            and self.has(CAP_OPERATION)  # nothing is sent before it has been read
            and entry.options.get(OPT_ALLOW_CONTROL)
        )
        self.advertisement: Advertisement | None = None
        self._pressed_at: float | None = None
        """When the button flag now showing was first seen; None while it is off."""
        self.rssi: int | None = None
        self.source: str | None = None
        self.poll_count = 0
        self.consecutive_failures = 0
        self.pairing_failures = 0
        self._refused_since: float | None = None
        """time.monotonic() of the first refusal since the last encrypted link."""
        self._refused_soon = False
        """That first refusal came soon after pairing."""
        self.reauth_raised = False
        self.advertising = False
        self.last_error: str | None = None
        self.last_frames: list[tuple[str, str]] = []
        self.last_read: frozenset[str] = frozenset()
        """What the last successful poll read; kept when the readings are dropped."""
        self.last_poll_seconds: float | None = None
        self.last_poll_source: str | None = None
        self._unavailable_logged = False
        self._cancel_tick: CALLBACK_TYPE | None = None
        self._polling = False
        self._paused = False
        self._closing = False
        self._link = asyncio.Lock()
        """Held by whatever is connected to the pump: a poll, a change or the options form."""
        self._reach = reach_of(hass, self.address)
        self._radio = async_get_radio(hass)
        """The queue all pumps share. Whatever connects takes its turn first and the link second,
        and gives them back the other way round: nothing waits for a turn while it has the link."""
        self._poll_put_off = False
        """A due poll was given up before it connected; it is still due."""
        self._read_at: float | None = None
        """time.monotonic() of the last good reading, whoever asked for it."""
        self._first_read: asyncio.Task[PumpData] | None = None
        """A reading that a change makes before it is sent."""
        self._requests: dict[str, object] = {}
        """Control -> the newest request waiting for the link."""
        self._write_task: asyncio.Task[WriteResult] | None = None
        self.must_read = True
        """No change is sent until a poll has read what the pump runs: after start-up, after the
        pump went away, and after a change until it has been read back."""
        self._check_start = False
        """A start was sent: the next reading has to show the pump at its owner's minimum."""
        self.limiter_ranges: dict[str, tuple[float, float]] = {}
        """Range of the ``max`` and ``min`` flow limiter in m³/h, once read."""
        self.setpoint_ranges: dict[int, SetpointRange] = {}
        """Range of each chosen mode's setpoint, once read. Its ``stored`` value may be old."""
        self.last_write: dict[str, str] | None = None
        """The last change and how it ended, for diagnostics."""
        self._poll_task: asyncio.Task[object] | None = None
        self._object_problems: set[str] = set()
        self._silent: dict[str, int] = {}
        """Optional step -> how many polls in a row it went silent."""
        self._skip_until: dict[str, int] = {}
        """Optional step -> the poll count from which it is tried again."""
        self.good_poll_seen = False
        self.forgetful_proxy = False
        self._failing_since: float | None = None
        self._issues: set[str] = set()
        self.version_errors: list[tuple[str, ObjectVersionError]] = []
        """(object, error) for each object the last poll got in a version it can't read."""
        self._version_issue: tuple[str, int, str] | None = None
        """(object, version, software) the open unknown-data-version issue names, if open."""
        self._last_run: tuple[int, int] | None = None
        """(start count, operating time saved before that run) of the newest run read."""
        self._uncounted_runs = 0
        """Runs in a row after which the pump's saved operating time had not moved."""
        self._uncounted_raised = False
        """That notice was raised already: once per start-up is enough."""
        self._software_checked_at: float | None = None
        """time.monotonic() of the last read of the software versions; None before the first."""
        self._software_checked_for: frozenset[tuple[str, int]] = frozenset()
        """The unreadable (object, version) pairs known at the last successful read."""
        self._software_check_failed = False
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            connections={(CONNECTION_BLUETOOTH, address)},
            manufacturer="Grundfos",
            model=entry.data.get(CONF_MODEL),
            name=entry.title,
            serial_number=entry.data.get(CONF_SERIAL_NUMBER),
            sw_version=entry.data.get(CONF_SOFTWARE_VERSION),
            hw_version=entry.data.get(CONF_BLE_SOFTWARE_VERSION),
        )

    @property
    def scan_interval(self) -> int:
        """Seconds between polls, from the options flow."""
        return int(self.entry.options.get(OPT_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))

    @property
    def poll_ok(self) -> bool:
        """False once several polls in a row have failed."""
        return self.consecutive_failures < FAILURES_BEFORE_UNAVAILABLE

    @property
    def connected(self) -> bool:
        """True when the pump advertises and the last polls succeeded with data."""
        return self.available and self.advertising and self.has_live_data

    @property
    def has_live_data(self) -> bool:
        """True when recent polls worked and the readings belong to this power-up."""
        return self.poll_ok and self.data.measurements is not None

    def reachability(self) -> str:
        """Home Assistant's account of the paths to the pump, for logs and diagnostics."""
        return bluetooth.async_address_reachability_diagnostics(
            self.hass, self.address.upper(), BluetoothReachabilityIntent.CONNECTION
        )

    def has(self, capability: str) -> bool:
        """Return True when the pairing-time probe found this optional object on the pump."""
        return capability in self.capabilities

    @callback
    def _async_start(self) -> None:
        super()._async_start()
        self._cancel_tick = async_track_time_interval(self.hass, self._async_tick, POLL_TICK)

    @callback
    def _async_stop(self) -> None:
        if self._cancel_tick is not None:
            self._cancel_tick()
            self._cancel_tick = None
        if self._poll_task is not None and not self._poll_task.done():
            self._poll_task.cancel()  # a poll must not outlive the entry
        if self._first_read is not None:
            self._first_read.cancel()
        super()._async_stop()

    async def async_stop_polling(self) -> None:
        """Let a running change finish, cancel a running poll and drop whatever is waiting."""
        self._closing = True
        if self._write_task is not None and not self._write_task.done():
            await asyncio.wait({self._write_task})
        for task in (self._first_read, self._poll_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.wait({task})
        self._debounced_poll.async_cancel()

    def _free(self) -> bool:
        return not self._link.locked()

    @contextlib.asynccontextmanager
    async def _linked(self) -> AsyncIterator[None]:
        """Hold the link for the length of the block."""
        async with self._link:
            try:
                yield
            finally:
                # Once it is released: a turn for this pump may have waited for it.
                self.hass.loop.call_soon(self._radio.look_again)

    async def async_wait_idle(self) -> bool:
        """Wait for whatever is connected to the pump to finish; False if it still isn't."""
        try:
            async with asyncio.timeout(LINK_TIMEOUT), self._linked():
                return True
        except TimeoutError:
            return False

    @callback
    def _async_tick(self, _now: datetime) -> None:
        """Track the pump's adverts and schedule a poll when one is due.

        Freshness is judged on connectable adverts only: a pump heard by a passive scanner alone
        cannot be polled, so it counts as gone.
        """
        heard = bluetooth.async_last_service_info(self.hass, self.address, connectable=False)
        info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
        now = monotonic_time_coarse()
        fresh = info is not None and now - info.time < ADVERT_STALE_SECONDS
        if heard is not None:
            self.rssi = heard.rssi
            self.source = heard.source
        if self.advertising and not fresh:
            self.advertising = False
            self._async_forget_data()
            self.async_update_listeners()
        if not fresh:
            return
        if not self.available:
            # After an outage a connectable advert can be stored without a callback, when a
            # non-connectable scanner was heard first, and the unchanging payload filters the
            # rest. The connectable history is emptied by the outage, so an entry here is new.
            if info is not None:
                self._async_handle_bluetooth_event(info, BluetoothChange.ADVERTISEMENT)
            return
        self.advertising = True
        if info is None:
            return
        age = None if self._last_poll is None else now - self._last_poll
        if self._needs_poll(info, age):
            self._last_service_info = info
            self._debounced_poll.async_schedule_call()

    @callback
    def pause_polling(self) -> None:
        """Hold polling while a pairing flow owns the pump's button window."""
        self._paused = True

    @callback
    def resume_polling(self) -> None:
        """Let polling continue."""
        self._paused = False

    @property
    def poll_interval(self) -> int:
        """Seconds between polls as things are: longer while re-pairing is outstanding."""
        return max(self.scan_interval, REAUTH_BACKOFF) if self.reauth_raised else self.scan_interval

    @callback
    def _needs_poll(
        self, service_info: BluetoothServiceInfoBleak, seconds_since_last_poll: float | None
    ) -> bool:
        if self._polling or self._in_use():
            return False
        if self.hass.state is not CoreState.running:
            return False
        if (
            seconds_since_last_poll is not None
            and seconds_since_last_poll < self.poll_interval
            and not self._poll_put_off
        ):
            return False
        if monotonic_time_coarse() - service_info.time > POLL_ADVERT_MAX_AGE:
            return False  # most likely just lost power; the advert check will say so
        return (
            bluetooth.async_ble_device_from_address(
                self.hass, service_info.device.address, connectable=True
            )
            is not None
        )

    def _in_use(self) -> bool:
        """Whether something else has the pump, or is about to."""
        return self._link.locked() or self._being_paired()

    def _being_paired(self) -> bool:
        """Whether someone is pairing: a connection now could take the window from them."""
        return self._paused or (
            self._pressed_at is not None
            and monotonic_time_coarse() - self._pressed_at < BUTTON_HOLD
        )

    def _heard_lately(self) -> bool:
        """Whether the pump still advertises, after a wait in which it may have lost power.

        A proxy may hear nothing while it connects to another pump, so this allows for the length of
        a turn and a few advertisements.
        """
        info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
        return info is not None and monotonic_time_coarse() - info.time <= ADVERT_STALE_SECONDS

    def _read_since(self, asked: float) -> bool:
        """Whether a good reading made since ``asked`` is recent, and nothing has undone it."""
        return (
            not self.must_read
            and self._read_at is not None
            and asked < self._read_at
            and time.monotonic() - self._read_at < POLL_TICK.total_seconds()
        )

    @callback
    def _async_forget_data(self) -> None:
        """Drop the last readings so that they cannot return as live on the next power-up."""
        if self.data.measurements is not None and not self._unavailable_logged:
            self.logger.info("%s: the pump stopped advertising", self.entry.title)
            self._unavailable_logged = True
        self.data = PumpData()
        self.must_read = True
        self._pressed_at = None  # a flag showing when the pump is back is a new press
        self.consecutive_failures = 0
        self._failing_since = None

    @callback
    def _async_handle_unavailable(self, service_info: BluetoothServiceInfoBleak) -> None:
        self.advertising = False
        self._async_forget_data()
        super()._async_handle_unavailable(service_info)

    @callback
    def _async_handle_bluetooth_event(
        self, service_info: BluetoothServiceInfoBleak, change: BluetoothChange
    ) -> None:
        advertisement = parse_advertisement(
            service_info.service_data.get(GRUNDFOS_SERVICE_UUID, b"")
        )
        if advertisement is not None:
            self.advertisement = advertisement
            if not advertisement.button_pressed:
                self._pressed_at = None
            elif self._pressed_at is None:
                self._pressed_at = service_info.time
        self.rssi = service_info.rssi
        self.source = service_info.source
        self.advertising = True
        super()._async_handle_bluetooth_event(service_info, change)

    async def _async_poll_pump(self, service_info: BluetoothServiceInfoBleak) -> PumpData:
        self._polling = True
        self._poll_task = asyncio.current_task()
        asked = time.monotonic()
        try:
            async with self._radio.turn(Purpose.READING, self._reach, self._free):
                if self._read_since(asked):
                    self._poll_put_off = False
                    return self.data  # a change that went first has read the pump
                gone = time.monotonic() - asked > 1 and not self._heard_lately()
                self._poll_put_off = gone or self._in_use()
                if self._poll_put_off:
                    return self.data
                async with self._linked():
                    return await self._async_poll_now(service_info)
        finally:
            self._polling = False
            self._poll_task = None

    async def _async_poll_now(self, service_info: BluetoothServiceInfoBleak) -> PumpData:
        """Read the pump, holding the link."""
        self.poll_count += 1
        try:
            async with asyncio.timeout(POLL_TIMEOUT):
                data = await self._async_attempt(service_info, retry=True)
                if data is None:
                    await asyncio.sleep(RETRY_PAUSE)
                    data = await self._async_attempt(service_info, retry=False)
                return data or self.data
        except Exception as err:
            self._record_failure(err)
            return self.data

    def _transport(self, fallback: BluetoothServiceInfoBleak | None = None) -> BleTransport:
        """Return an unconnected transport to the pump."""
        device = bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)
        if device is None and fallback is not None:
            device = fallback.device
        if device is None:
            raise GrundfosConnectionError("no Bluetooth proxy that can connect hears the pump")
        return BleTransport(
            device,
            name=self.entry.title,
            max_attempts=2,
            device_callback=lambda: bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            ),
        )

    async def _async_attempt(
        self, service_info: BluetoothServiceInfoBleak, *, retry: bool
    ) -> PumpData | None:
        """Run one connection; None means "try once more on a fresh link"."""
        self.version_errors = []
        transport = self._transport(service_info)
        pump = GrundfosPump(transport, self.profile)
        started = time.monotonic()
        try:
            await transport.connect()
            self._reset_pairing_evidence()  # encrypted: whatever fails from here isn't the bond
            self.logger.debug(
                "%s: connected via %s in %.2f s",
                self.entry.title,
                redact_address(transport.last_source),
                time.monotonic() - started,
            )
            data = await self._read(pump)
        except PairingRequired as err:
            self._note_refusal(err, transport.last_source)
            return self.data
        except PairingUnsupported as err:
            self._raise_issue(
                ISSUE_PROXY_CANNOT_PAIR, {"proxy": self._scanner_name(transport.last_source)}
            )
            self._record_failure(err)
            return self.data
        except (GrundfosError, BleakError, TimeoutError) as err:
            if retry and isinstance(err, (RequestTimeout, ConnectionLost)):
                self.logger.debug("%s: retrying after %s", self.entry.title, scrub(str(err)))
                return None
            # Only a refusal at the encryption step counts against the bond. A link that
            # comes up and then goes silent or drops is the radio, and must not ask the
            # user to re-pair: a later poll on the same bond usually works again. One that
            # doesn't come up says nothing either way.
            self._record_failure(err)
            return self.data
        finally:
            self.last_frames = [
                (direction, frame.hex(" ")) for direction, frame in transport.last_frames
            ]
            self._note_link(transport)
            await transport.disconnect()
        self.last_poll_seconds = round(time.monotonic() - started, 2)
        self.last_poll_source = transport.last_source
        self.logger.debug(
            "%s: poll via %s done and disconnected in %.2f s; read %s",
            self.entry.title,
            redact_address(transport.last_source),
            self.last_poll_seconds,
            ", ".join(sorted(data.read)) or "measurements only",
        )
        self._accept(data)
        return data

    def _accept(self, data: PumpData) -> None:
        """Take note of a good reading, from a poll or right after a change."""
        self.last_read = data.read
        self._read_at = time.monotonic()
        self._record_success()
        self._update_version_issue()
        if data.statistics is not None:
            self._update_uncounted_issue(data.statistics)
        if data.operation is not None:
            self.must_read = False
            self._update_stopped_issue(data.operation)
            stored = None if data.stored_setpoint is None else data.stored_setpoint.setpoint
            above = runs_above_minimum(data.operation, stored, self.permissions)
            running = data.operation.operation_mode == OperationMode.AUTO
            if self._check_start and running and not above:
                self._raise_below_minimum()
            self._check_start = False
            if above:
                ir.async_delete_issue(
                    self.hass, DOMAIN, f"{ISSUE_BELOW_MINIMUM}_{self.entry.entry_id}"
                )

    # -- changing the pump ---------------------------------------------------------------------

    def _require_possible(self) -> None:
        """Raise unless a change could be sent once the link is free."""
        if self._closing or self.hass.state is not CoreState.running:
            raise self._error("not_running")
        if not self.control_allowed:
            raise self._error("control_off")
        if self._paused:
            raise self._error("pairing")
        if not self.advertising:
            raise self._error("out_of_reach")

    def _require_ready(self) -> None:
        """Raise unless a change may be sent now."""
        self._require_possible()
        if self.must_read:
            raise self._error("must_read")

    def _error(self, key: str, **placeholders: str) -> HomeAssistantError:
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"name": self.entry.title, **placeholders},
        )

    async def async_write(
        self,
        control: str,
        change: Callable[[GrundfosPump], Awaitable[WriteResult]],
        *,
        mode: ControlMode | None = None,
        starts: bool = False,
    ) -> WriteResult:
        """Send one change, read the pump back and return how it ended.

        ``mode`` is the control mode that a mode or setpoint change is about. ``starts`` says that
        it starts the pump, which the library does at whatever setpoint the pump has stored.

        It waits for its turn at the radio, ahead of polls, and for whatever is connected to the
        pump. If the pump has yet to be read and a poll for that is waiting, it makes that reading
        itself, first and in the same turn.
        Of several requests waiting for one ``control`` only the newest is sent. A request given up
        while it waits is never sent; once it has the link it runs to its end, whatever happens to
        its caller.
        """
        self._require_possible()
        request = object()
        self._requests[control] = request
        turn = await self._radio.acquire(Purpose.CHANGE, self._reach, self._free)
        linked = False
        try:
            linked = await self._link.acquire()
            if self.must_read and self._polling and self._requests.get(control) is request:
                await self._async_read_first()
            self._claim(control, request)
            task = self.hass.async_create_task(
                self._async_write_now(control, _Change(change, mode, starts)),
                f"{DOMAIN} change",
                eager_start=False,
            )
        except BaseException:
            if linked:
                self._link.release()
            self._radio.release(turn)
            raise
        self._write_task = task
        task.add_done_callback(lambda task: self._write_done(task, turn))
        await asyncio.wait({task})  # giving up here doesn't stop it
        return task.result()

    async def _async_read_first(self) -> None:
        """Make the reading that a waiting poll is due to make; holds the link."""
        self._require_possible()
        info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
        if info is None:
            return  # what follows says that the pump has to be read
        self._first_read = self.hass.async_create_task(
            self._async_poll_now(info), f"{DOMAIN} reading before a change"
        )
        try:
            await asyncio.wait({self._first_read})
        finally:
            if not self._first_read.done():  # given up
                self._first_read.cancel()
                await asyncio.wait({self._first_read})
            self._first_read = None
        self.async_update_listeners()

    def _claim(self, control: str, request: object) -> None:
        """Take ``request``'s turn; raise if a newer one replaced it or things changed meanwhile."""
        if self._requests.get(control) is not request:
            raise self._error("replaced")
        del self._requests[control]
        self._require_ready()

    @callback
    def _write_done(self, task: asyncio.Task[WriteResult], turn: Turn) -> None:
        self._write_task = None
        self._link.release()
        self._radio.release(turn)
        if not task.cancelled():
            task.exception()  # seen, even when the caller has gone

    async def _async_write_now(self, control: str, change: _Change) -> WriteResult:
        """Connect, make sure which pump this is, send the change once and read back.

        When the link fails while it is certain that nothing was sent, all of it is done once more
        on a fresh connection, checks included.
        """
        transport: BleTransport | None = None
        try:
            transport = self._transport()
            try:
                try:
                    result = await self._async_send(transport, change)
                except (RequestTimeout, ConnectionLost) as err:  # what a reading retries on
                    if not self._may_try_again() or not self._surely_unsent(transport, change):
                        raise
                    self.logger.debug(
                        "%s: nothing sent yet, trying again after %s",
                        self.entry.title,
                        scrub(str(err)),
                    )
                    change.pump = None
                    await transport.disconnect()
                    await asyncio.sleep(RETRY_PAUSE)
                    transport = self._transport()
                    result = await self._async_send(transport, change)
            finally:
                if change.pump is not None:
                    self._check_start = change.starts and change.maybe_sent
                    await self._async_read_back(change.pump, sent=change.maybe_sent)
        except WriteFailed as err:
            self._note_write(control, str(err.outcome), err)
            raise self._write_error(err) from err
        except (WriteRefused, NotSupported) as err:
            self._note_write(control, "refused", err)
            # A flow limit is in the same units as constant flow's setpoint.
            key, values = refusal(
                err, ControlMode.CONSTANT_FLOW if change.mode is None else change.mode
            )
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=key,
                translation_placeholders={"name": self.entry.title, **values},
            ) from err
        except (GrundfosError, BleakError, TimeoutError) as err:
            self._note_write(
                control, str(WriteOutcome.UNKNOWN) if change.maybe_sent else "not sent", err
            )
            if change.maybe_sent:
                raise self._error("unknown") from err
            raise self._error("not_sent", reason=scrub(str(err)) or type(err).__name__) from err
        finally:
            if transport is not None:
                self.last_frames = [
                    (direction, frame.hex(" ")) for direction, frame in transport.last_frames
                ]
                self._note_link(transport)
                await transport.disconnect()
        self._note_write(control, str(result.outcome), None)
        if result.control_source_changed:
            self.logger.warning(
                "%s: changing %s also changed what controls the pump", self.entry.title, control
            )
        return result

    async def _async_send(self, transport: BleTransport, change: _Change) -> WriteResult:
        """Connect, make sure which pump this is and send the change once."""
        # Without a profile the library writes nothing until the pump has said what it is.
        pump = GrundfosPump(transport, permissions=self.permissions)
        await transport.connect()
        identity = await pump.read_identity(strings=False)
        if identity.profile is not self.profile:
            raise self._error("other_pump")
        change.pump = pump
        if change.deadline is None:
            change.deadline = self.hass.loop.time() + WRITE_TIMEOUT
        try:
            change.maybe_sent = True
            async with asyncio.timeout_at(change.deadline):
                return await change.send(pump)
        except WriteFailed as err:
            if err.may_be_below_minimum:
                self._raise_below_minimum()  # the reading that follows may close it again
            raise
        except GrundfosError:
            # The library's promise is that nothing was sent; believe the frames over it.
            change.maybe_sent = holds_write(transport.last_frames)
            if change.maybe_sent and change.mode is not None:
                self._raise_below_minimum()
            raise
        except BaseException:
            if change.mode is not None:
                self._raise_below_minimum()  # cut off: only a reading can tell
            raise

    def _may_try_again(self) -> bool:
        """Whether a second try would be in nobody's way and the pump is still there."""
        return not (self._closing or self._being_paired()) and self.advertising

    @staticmethod
    def _surely_unsent(transport: BleTransport, change: _Change) -> bool:
        """Whether nothing can have reached the pump: neither the library nor the frames say so."""
        frames = transport.last_frames
        if len(frames) == getattr(frames, "maxlen", None):
            return False  # the record is full, so an older frame may be missing
        return not change.maybe_sent and not holds_write(frames)

    def _write_error(self, err: WriteFailed) -> HomeAssistantError:
        keys = {
            WriteOutcome.REJECTED: "rejected",
            WriteOutcome.PARTIAL: "partial",
            WriteOutcome.ADJUSTED: "below_minimum",
        }
        operation = err.operation if self.must_read else self.data.operation
        return self._error(
            keys.get(err.outcome, "unknown"),
            mode="?" if operation is None else _mode_text(operation.control_mode),
            setpoint="?"
            if operation is None
            else show_setpoint(operation.control_mode, operation.setpoint),
        )

    def _raise_below_minimum(self) -> None:
        """Keep a notice until a reading shows the pump at or above its owner's minimum."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{ISSUE_BELOW_MINIMUM}_{self.entry.entry_id}",
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_BELOW_MINIMUM,
            translation_placeholders={"name": self.entry.title},
        )

    def _note_write(self, control: str, outcome: str, err: BaseException | None) -> None:
        """Log how a change ended and keep it for diagnostics."""
        self.last_write = {
            "at": dt_util.utcnow().isoformat(timespec="seconds"),
            "control": control,
            "outcome": outcome,
            "error": "" if err is None else f"{type(err).__name__}: {err}",
        }
        good = outcome in (WriteOutcome.APPLIED, WriteOutcome.UNCHANGED)
        self.logger.log(
            logging.INFO if good else logging.WARNING,
            "%s: changing %s: %s%s",
            self.entry.title,
            control,
            outcome,
            "" if err is None else f" ({scrub(str(err)) or type(err).__name__})",
        )

    async def _async_read_back(self, pump: GrundfosPump, *, sent: bool) -> None:
        """Read the pump after a change, on the same link if it still stands.

        If something was ``sent`` and the reading doesn't show what the pump runs, nothing more is
        sent until a poll does. The controls keep showing the last reading until then.
        """
        self.version_errors = []
        data: PumpData | None = None
        try:
            async with asyncio.timeout(READ_BACK_TIMEOUT):
                if not pump.transport.is_connected:
                    await pump.transport.connect()
                data = await self._read(pump)
        except (GrundfosError, BleakError, TimeoutError) as err:
            self.logger.debug(
                "%s: could not read back: %s",
                self.entry.title,
                scrub(str(err)) or type(err).__name__,
            )
        else:
            self.data = data
            self._last_poll = monotonic_time_coarse()
            self._poll_put_off = False
            self._accept(data)
        finally:
            if data is None or data.operation is None:
                self.must_read = self.must_read or sent
                self._skip_until.pop(CAP_OPERATION, None)
                self._last_poll = None  # poll at the next chance
        self.async_update_listeners()

    @contextlib.asynccontextmanager
    async def _async_connected(self) -> AsyncIterator[GrundfosPump]:
        """Hold the link and connect, for reads outside the polls; permits no writes."""
        async with self._radio.turn(Purpose.CHANGE, self._reach, self._free), self._linked():
            if self._closing or self._paused:
                raise GrundfosConnectionError("the pump is being set up or paired")
            transport = self._transport()
            try:
                await transport.connect()
                yield GrundfosPump(transport)
            finally:
                await transport.disconnect()

    async def async_read_control_facts(self) -> ControlFacts | None:
        """Ask the pump what it is and its setpoint ranges; None for a pump without a profile."""
        async with asyncio.timeout(2 * POLL_TIMEOUT), self._async_connected() as pump:
            identity = await pump.read_identity(strings=False)
            if identity.profile is None or identity.family is None or identity.type is None:
                return None
            ranges: dict[int, SetpointRange] = {}
            if identity.profile.writes_enabled:
                await pump.read_operation()  # without it nothing could ever be sent
                ranges = await read_setpoint_ranges(pump)
            return ControlFacts(identity.family, identity.type, identity.profile, ranges)

    def _update_stopped_issue(self, operation: OperationState) -> None:
        """Keep a repair notice for as long as a pump under control is stopped.

        It outlives restarts and power cuts, as the stop does; only a reading closes it.
        """
        issue_id = f"{ISSUE_STOPPED}_{self.entry.entry_id}"
        if not self.control_allowed or operation.operation_mode != OperationMode.STOP:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_STOPPED if self.permissions.start else ISSUE_STOPPED_NO_START,
            translation_placeholders={"name": self.entry.title},
        )

    def _update_uncounted_issue(self, statistics: Statistics) -> None:
        """Keep a repair notice while the pump's operating time misses whole runs.

        The pump saves its operating time at a start and then every few minutes of that run, so
        a run that a power cut ends sooner is lost. The operating time less the current run is
        what was saved before it: if a new run starts from the same value, the last one is lost.
        Only for those who show the operating time, once per start-up, and never again once
        they ignored it.
        """
        starts, total, run = (
            statistics.start_count,
            statistics.operating_time_s,
            statistics.last_cycle_s,
        )
        if starts is None or total is None or run is None:
            return
        saved = total - run
        last, self._last_run = self._last_run, (starts, saved)
        if last is None or starts == last[0]:
            return
        if starts > last[0] and abs(saved - last[1]) <= SAVED_TIME_TOLERANCE:
            self._uncounted_runs += 1
        else:
            self._uncounted_runs = 0
        issue_id = f"{ISSUE_RUNS_NOT_COUNTED}_{self.entry.entry_id}"
        if self._uncounted_runs == 0 or not self._shows_operating_time():
            async_close_unless_ignored(self.hass, issue_id)
        elif self._uncounted_runs >= UNCOUNTED_RUNS_BEFORE_ISSUE and not self._uncounted_raised:
            self._uncounted_raised = True
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                learn_more_url=SWITCHED_PUMPS_URL,
                translation_key=ISSUE_RUNS_NOT_COUNTED,
                translation_placeholders={"name": self.entry.title},
            )

    def _shows_operating_time(self) -> bool:
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{self.address}_operating_time")
        entity = None if entity_id is None else registry.async_get(entity_id)
        return entity is not None and entity.disabled_by is None

    async def _read(self, pump: GrundfosPump) -> PumpData:
        """Read the measurements, then whatever optional objects can be had.

        Nothing is carried over from the last poll. A link error during the optional reads
        brings the link up once more and goes on from the object that failed; an object that
        stays silent on the fresh link is skipped for 1, 2, 4 ... 32 polls.
        """
        data = PumpData(
            measurements=await self._read_measurements(pump), polled_at=time.monotonic()
        )
        read: set[str] = set()

        async def operation() -> None:
            data.operation = await pump.read_operation()

        async def stored_setpoint() -> None:
            if data.operation is not None:
                data.stored_setpoint = await self._read_stored_setpoint(pump, data.operation)

        async def faults() -> None:
            data.faults = await pump.read_faults()

        async def autonight() -> None:
            data.autonight = await pump.read_autonight()

        async def limiters() -> None:
            data.max_limiter, data.min_limiter = await pump.read_flow_limiters()

        async def statistics() -> None:
            data.statistics = await pump.read_statistics()

        async def temperatures() -> None:
            data.temperatures = await pump.read_temperatures()

        async def energy() -> None:
            data.energy_kwh = await pump.read_energy_kwh()

        # (name, capabilities it needs and provides, read); the stored setpoint, diagnostics
        # only, goes last so that it cannot cost the others their turn.
        steps: tuple[tuple[str, tuple[str, ...], Callable[[], Awaitable[None]]], ...] = (
            (CAP_OPERATION, (CAP_OPERATION,), operation),
            (CAP_ALARMS, (CAP_ALARMS, CAP_WARNINGS), faults),
            (CAP_AUTONIGHT, (CAP_AUTONIGHT,), autonight),
            (CAP_MAX_FLOW_LIMITER, (CAP_MAX_FLOW_LIMITER, CAP_MIN_FLOW_LIMITER), limiters),
            (CAP_STATISTICS, (CAP_STATISTICS,), statistics),
            (CAP_TEMPERATURES, (CAP_TEMPERATURES,), temperatures),
            (CAP_ENERGY, (CAP_ENERGY,), energy),
            ("stored_setpoint", (), stored_setpoint),
        )
        reconnected = False
        for key, capabilities, step in steps:
            if not all(self.has(capability) for capability in capabilities):
                continue
            if self.poll_count < self._skip_until.get(key, 0):
                continue
            try:
                try:
                    await step()
                except GrundfosConnectionError as err:
                    if reconnected:
                        raise
                    reconnected = True
                    self.logger.debug(
                        "%s: %s failed (%s); retrying on a fresh link", self.entry.title, key, err
                    )
                    await pump.transport.connect()
                    try:
                        await step()
                    except RequestTimeout:
                        self._note_silence(key)
                        raise
            except GrundfosConnectionError as err:
                self.logger.debug(
                    "%s: keeping a partial read: %s", self.entry.title, scrub(str(err))
                )
                break  # the rest of this poll's optional values stay unread (None)
            except (NotSupported, ProtocolError) as err:
                self._note_object_problem(key, err)
            else:
                read.update(capabilities)
                self._note_answer(key)
        data.read = frozenset(read)
        await self._read_setpoint_ranges(pump)
        await self._read_limiter_ranges(pump)
        await self._check_software(pump)
        return data

    async def _read_setpoint_ranges(self, pump: GrundfosPump) -> None:
        """Read the range of each chosen mode's setpoint once."""
        for mode, minimum in self.permissions.modes.items():
            if minimum is None or mode in self.setpoint_ranges:
                continue
            async with self._optional_range(pump, f"{mode_name(mode)}_range") as wanted:
                if wanted:
                    self.setpoint_ranges.update(await read_setpoint_ranges(pump, {mode}))

    @contextlib.asynccontextmanager
    async def _optional_range(self, pump: GrundfosPump, key: str) -> AsyncIterator[bool]:
        """Yield whether to read ``key`` now; one that stays silent is skipped for a while.

        A silent object closes the link, so what comes after it waits for the next poll.
        """
        if not pump.transport.is_connected or self.poll_count < self._skip_until.get(key, 0):
            yield False
            return
        try:
            yield True
        except RequestTimeout:
            self._note_silence(key)
        except GrundfosError as err:
            self.logger.debug("%s: no %s: %s", self.entry.title, key, scrub(str(err)))
        else:
            self._note_answer(key)

    async def _read_limiter_ranges(self, pump: GrundfosPump) -> None:
        """Read each flow limiter's range once, when the owner lets them be changed."""
        if not self.permissions.flow_limiters:
            return
        for name in ("max", "min"):
            if name in self.limiter_ranges:
                continue
            async with self._optional_range(pump, f"{name}_flow_limiter_range") as wanted:
                found = await read_limiter_range(pump, name) if wanted else None
                if found is not None:
                    self.limiter_ranges[name] = found

    async def _check_software(self, pump: GrundfosPump) -> None:
        """Re-read the pump's software versions when due, and record a change.

        Due on the first poll after start-up, a day after the last read, and when the pump
        sends data in a version this integration can't read, the usual sign of a software
        update. A failed read prompted by such data is tried again after an hour; otherwise
        a failed read waits for the next due time. The read is capped so that the poll still
        ends within POLL_TIMEOUT.
        """
        unreadable = frozenset((key, err.received) for key, err in self.version_errors)
        now = time.monotonic()
        last = self._software_checked_at
        new_data_problem = not unreadable <= self._software_checked_for and (
            not self._software_check_failed or last is None or now - last >= SOFTWARE_CHECK_RETRY
        )
        due = last is None or now - last >= SOFTWARE_CHECK_INTERVAL or new_data_problem
        if not due or not pump.transport.is_connected:
            return
        self._software_checked_at = now
        try:
            async with asyncio.timeout(SOFTWARE_CHECK_TIMEOUT):
                software = await pump.read_string(StringId.SOFTWARE_VERSION)
                ble_software = await pump.read_string(StringId.BLE_SOFTWARE_VERSION)
        except (GrundfosError, TimeoutError) as err:
            self._software_check_failed = True
            self.logger.debug(
                "%s: could not read the software versions: %s",
                self.entry.title,
                scrub(str(err) or type(err).__name__),
            )
            return
        self._software_check_failed = False
        self._software_checked_for = unreadable
        self._record_software(software, ble_software)

    def _record_software(self, software: str | None, ble_software: str | None) -> None:
        """Store software versions that differ from the entry's, in the entry and the device."""
        changes = {
            key: value
            for key, value in (
                (CONF_SOFTWARE_VERSION, software),
                (CONF_BLE_SOFTWARE_VERSION, ble_software),
            )
            if value and value != self.entry.data.get(key)
        }
        if not changes:
            return
        for key, value in changes.items():
            self.logger.warning(
                "%s: the pump's %s changed from %s to %s",
                self.entry.title,
                key.replace("_", " "),
                self.entry.data.get(key) or "unknown",
                value,
            )
        self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, **changes})
        self.device_info["sw_version"] = self.entry.data.get(CONF_SOFTWARE_VERSION)
        self.device_info["hw_version"] = self.entry.data.get(CONF_BLE_SOFTWARE_VERSION)
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(registry, self.entry.entry_id):
            registry.async_update_device(
                device.id,
                sw_version=self.device_info["sw_version"],
                hw_version=self.device_info["hw_version"],
            )

    async def _read_measurements(self, pump: GrundfosPump) -> Measurements:
        """Read the process values and the motor state, keeping one when the other fails.

        A pump software update can change one object's layout (the motor state went from
        version 2 to 3 on the ALPHA HWR); the values of the other object are still good. Only
        when neither can be read does the poll fail. Any other fault (a lost link, a corrupt or
        malformed frame) fails it at once, as before: the last readings then stay until
        FAILURES_BEFORE_UNAVAILABLE polls have failed, rather than half of them going unknown.
        """
        parts: dict[str, bytes] = {}
        problems: list[GrundfosError] = []
        for spec in (pump.spec("process_values"), pump.spec("motor_state")):
            try:
                parts[spec.key] = (await pump.get_object(spec)).data
            except (NotSupported, ObjectVersionError) as err:
                self._note_object_problem(spec.key, err)
                problems.append(err)
        if not parts:
            await self._check_software(pump)  # the poll ends here; a new software explains it
            raise problems[0]
        return decode_measurements(
            parts.get("process_values", b""), parts.get("motor_state", b""), pump.profile
        )

    def _note_answer(self, key: str) -> None:
        """Read an object at every poll again once it has answered."""
        if self._silent.pop(key, None) is not None:
            self._skip_until.pop(key, None)
            self.logger.info("%s: %s answers again", self.entry.title, key)

    def _note_silence(self, key: str) -> None:
        """Skip an object that went silent for 1, 2, 4 ... 32 polls."""
        count = self._silent.get(key, 0) + 1
        self._silent[key] = count
        skip = min(2 ** (count - 1), MAX_SILENT_BACKOFF)
        self._skip_until[key] = self.poll_count + 1 + skip
        if count == 1:
            self.logger.info(
                "%s: %s did not answer on a fresh link; skipping it for a while",
                self.entry.title,
                key,
            )

    async def _read_stored_setpoint(
        self, pump: GrundfosPump, operation: OperationState
    ) -> UserSetpoint | None:
        """Read the running mode's saved setpoint; None when the pump has no such object."""
        try:
            return await pump.read_user_setpoint(ControlMode(operation.control_mode))
        except (NotSupported, ProtocolError, ValueError) as err:
            self.logger.debug("%s: no stored setpoint: %s", self.entry.title, scrub(str(err)))
            return None

    def _note_object_problem(self, capability: str, err: Exception) -> None:
        if isinstance(err, ObjectVersionError):
            self.version_errors.append((capability, err))
        if capability not in self._object_problems:
            self._object_problems.add(capability)
            raw = getattr(err, "raw", None)
            self.logger.info(
                "%s: could not read %s, keeping the rest: %s%s",
                self.entry.title,
                capability,
                err,
                f" (frame {raw.hex(' ')})" if isinstance(raw, bytes) else "",
            )

    def _scanner_name(self, source: str | None) -> str:
        """Return the name the user gave the adapter or proxy ``source``, for repair texts."""
        for scanner in bluetooth.async_current_scanners(self.hass):
            if scanner.source == source:
                return str(scanner.name)
        return source or "unknown"

    def _attempt_used_bonded_path(self, source: str | None) -> bool:
        """Whether a refused attempt went through the adapter or proxy that holds the bond.

        The transport reports the path Home Assistant chose for the attempt. Without it, the
        bonded path counts when it at least hears the pump.
        """
        paired = self.entry.data.get(CONF_PAIRED_SOURCE)
        if not paired or paired == "unknown":
            return True
        if source is not None:
            return bool(source == paired)
        return any(
            device.scanner.source == paired
            for device in bluetooth.async_scanner_devices_by_address(
                self.hass, self.address, connectable=True
            )
        )

    def _reset_pairing_evidence(self) -> None:
        self.pairing_failures = 0
        self._refused_since = None

    def _note_link(self, transport: BleTransport) -> None:
        """Close the request to pair again if the pump answered, whatever failed afterwards.

        It never answers a link that isn't encrypted, so an answer means that the bond works.
        """
        if transport.reply_seen:
            self._bond_works()

    def _bond_works(self) -> None:
        self._reset_pairing_evidence()
        if self.reauth_raised:
            self._close_open_reauth()

    def _note_refusal(self, err: PairingRequired, source: str | None) -> None:
        self._record_failure(err)
        if self.forgetful_proxy:
            return  # the repair issue says what to do; re-pairing alone would loop
        if not self._attempt_used_bonded_path(source):
            return  # that path never held the bond: says nothing about it
        now = time.monotonic()
        if self._refused_since is None:
            self._refused_since = now
            self._refused_soon = self._recently_paired()
        self.pairing_failures += 1
        if (
            self.pairing_failures < MAX_PAIRING_FAILURES
            or now - self._refused_since < REFUSAL_PERIOD
        ):
            return  # may be the proxy having a bad moment
        if self.good_poll_seen and self._refused_soon:
            # A bond that worked and was refused within minutes of pairing: the proxy forgot
            # it (ESP-IDF 5.5.6 does after one session). Re-pairing would only start the loop.
            self.forgetful_proxy = True
            self._reset_pairing_evidence()
            self._raise_issue(ISSUE_PROXY_FORGETS_BOND, {"proxy": self._scanner_name(source)})
            return
        self._raise_reauth(str(err))

    def _recently_paired(self) -> bool:
        paired_at = dt_util.parse_datetime(str(self.entry.data.get(CONF_PAIRED_AT) or ""))
        if paired_at is None:
            return False
        return (dt_util.utcnow() - paired_at).total_seconds() < FORGETFUL_PROXY_WINDOW

    def _raise_issue(self, issue_id: str, placeholders: dict[str, str]) -> None:
        if issue_id in self._issues:
            return
        self._issues.add(issue_id)
        self.logger.warning("%s: raising repair issue %s", self.entry.title, issue_id)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{issue_id}_{self.entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=issue_id,
            translation_placeholders={"name": self.entry.title, **placeholders},
        )

    def _update_version_issue(self) -> None:
        """Open, update or close the issue for data in a version this integration can't read.

        Called after each poll that read the pump, and after one that failed on such data
        alone. It names the first unreadable object; it closes once a poll reads everything.
        """
        issue_id = f"{ISSUE_UNKNOWN_DATA_VERSION}_{self.entry.entry_id}"
        if not self.version_errors:
            if self._version_issue is not None:
                self._version_issue = None
                self.logger.info("%s: the pump's data can be read again", self.entry.title)
            # Also one left open by an earlier coordinator of this entry (a reload).
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        capability, err = self.version_errors[0]
        software = str(self.entry.data.get(CONF_SOFTWARE_VERSION) or "unknown")
        if self._version_issue == (capability, err.received, software):
            return
        self._version_issue = (capability, err.received, software)
        self.logger.warning(
            "%s: the pump answered its %s in data version %s, which this version can't read "
            "(it reads %s; pump software %s); raising a repair issue",
            self.entry.title,
            capability,
            err.received,
            err.expected,
            software,
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            learn_more_url=REPORTING_URL,
            translation_key=ISSUE_UNKNOWN_DATA_VERSION,
            translation_placeholders={
                "name": self.entry.title,
                "object": capability.replace("_", " "),
                "received": str(err.received),
                "expected": " or ".join(str(v) for v in accepted_versions(err)),
                "software": software,
            },
        )

    def _clear_issues(self) -> None:
        for issue_id in (ISSUE_PROXY_FORGETS_BOND, ISSUE_PROXY_CANNOT_PAIR, ISSUE_UNREACHABLE):
            ir.async_delete_issue(self.hass, DOMAIN, f"{issue_id}_{self.entry.entry_id}")
        self._issues.clear()

    def _raise_reauth(self, reason: str) -> None:
        if self.reauth_raised or self.entry.state is not ConfigEntryState.LOADED:
            return
        self.reauth_raised = True
        self.logger.warning(
            "%s: %s; it needs pairing again (press its Bluetooth button when the repair asks)",
            self.entry.title,
            scrub(reason),
        )
        self.entry.async_start_reauth(self.hass)

    def _close_open_reauth(self) -> None:
        """Close the repair, as the bond works: re-pairing now would only move it."""
        self.reauth_raised = False
        flows = self.hass.config_entries.flow.async_progress_by_handler(
            DOMAIN, match_context={"source": SOURCE_REAUTH, "entry_id": self.entry.entry_id}
        )
        for flow in flows:
            self.hass.config_entries.flow.async_abort(flow["flow_id"])

    def _record_failure(self, err: BaseException) -> None:
        self.consecutive_failures += 1
        self.last_error = f"{type(err).__name__}: {err}"
        now = time.monotonic()
        if self._failing_since is None:
            self._failing_since = now
        if self.version_errors:
            # The pump answers; "unreachable" would send the user re-pairing for nothing. This
            # holds even when another object's fault is the error that ended the poll.
            self._update_version_issue()
        elif now - self._failing_since >= OUTAGE_ISSUE_AFTER and self.advertising:
            self._raise_issue(ISSUE_UNREACHABLE, {"error": self.last_error})
        if (
            self.consecutive_failures == FAILURES_BEFORE_UNAVAILABLE
            and not self._unavailable_logged
        ):
            self.logger.info(
                "%s: cannot read the pump (%s); it will show as unavailable until a poll "
                "succeeds. Bluetooth: %s",
                self.entry.title,
                scrub(self.last_error),
                scrub_scanners(self.hass, self.reachability()),
            )
            self._unavailable_logged = True
        else:
            self.logger.debug("%s: poll failed: %s", self.entry.title, scrub(self.last_error))
        self.async_update_listeners()

    def _record_success(self) -> None:
        if self._unavailable_logged:
            self.logger.info("%s: the pump is reachable again", self.entry.title)
            self._unavailable_logged = False
        self.consecutive_failures = 0
        self.last_error = None
        self._failing_since = None
        if self._issues or not self.good_poll_seen:
            self._clear_issues()  # also those left from before a restart
        self.good_poll_seen = True
        self.forgetful_proxy = False
        self._bond_works()


def _mode_text(mode: int) -> str:
    try:
        return mode_name(mode).replace("_", " ")
    except ValueError:
        return str(mode)


def accepted_versions(err: ObjectVersionError) -> tuple[int, ...]:
    """Return the versions the library reads for the refused object (0.5.1 adds compatible ones)."""
    return (err.expected, *getattr(err, "compatible", ()))
