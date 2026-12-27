"""Watching for presses of the pump's Bluetooth button while pairing.

The pump accepts pairing for about three seconds after a press, and shows a flag in its
advertisement for about four. Some pumps keep the flag up long after a press: then it proves
nothing, but every advertisement with it is worth a try, or a real press would be missed.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from types import TracebackType
from typing import Self

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_process_advertisements,
)
from homeassistant.core import HomeAssistant, callback

from grundfos_ble import GRUNDFOS_SERVICE_UUID, parse_advertisement

from .const import BUTTON_FLAG_MAX_AGE, BUTTON_WAIT_TIMEOUT, BUTTON_WINDOW

LOOK_AGAIN: float = 0.25
"""Seconds between looks at the latest advertisement: one that repeats the last isn't announced."""


def button_flag(service_info: BluetoothServiceInfoBleak) -> bool | None:
    """Return the button flag of an advertisement, None if it isn't a pump's."""
    advertisement = parse_advertisement(service_info.service_data.get(GRUNDFOS_SERVICE_UUID, b""))
    return None if advertisement is None else advertisement.button_pressed


class PressWatch:
    """Listens to one pump for BUTTON_WAIT_TIMEOUT seconds, from entry to exit.

    Only a flag that goes on in that time is a press that was seen to happen: one that shows at the
    start may be on for long already.
    """

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        """Prepare to listen for ``address``."""
        self._hass = hass
        self._address = address
        self._ends = time.monotonic() + BUTTON_WAIT_TIMEOUT
        self._latest: BluetoothServiceInfoBleak | None = None
        self._idle = False
        """The flag was off when last looked at."""
        self._pressed_at: float | None = None
        """When the flag went from off to on, if that was seen."""
        self._used = 0.0
        """Time of the advertisement the last wait ended on."""
        self._changed = asyncio.Event()
        self._listener: asyncio.Task[None] | None = None

    async def __aenter__(self) -> Self:
        """Start listening, from what the pump last announced."""
        self._look()
        self._listener = self._hass.async_create_task(self._async_listen())
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Stop listening."""
        if self._listener is not None:
            self._listener.cancel()
            await asyncio.wait({self._listener})

    async def _async_listen(self) -> None:
        """Take every change in the advertisement, and have the scanners look for them."""

        @callback
        def heard(service_info: BluetoothServiceInfoBleak) -> bool:
            self._note(service_info)
            self._changed.set()
            return False

        with contextlib.suppress(TimeoutError):
            await async_process_advertisements(
                self._hass,
                heard,
                {"address": self._address},
                BluetoothScanningMode.ACTIVE,
                int(BUTTON_WAIT_TIMEOUT),
            )

    @callback
    def _note(self, service_info: BluetoothServiceInfoBleak) -> None:
        pressed = button_flag(service_info)
        if pressed is None or (self._latest is not None and service_info.time <= self._latest.time):
            return
        self._latest = service_info
        if not pressed:
            self._idle = True
            self._pressed_at = None
        elif self._idle:
            self._idle = False
            self._pressed_at = service_info.time

    def _look(self) -> None:
        info = bluetooth.async_last_service_info(self._hass, self._address, connectable=True)
        if info is not None:
            self._note(info)

    async def async_wait(self) -> None:
        """Wait for a fresh advertisement with the flag; raise TimeoutError when time is up.

        Each advertisement ends one wait only.
        """
        while True:
            self._changed.clear()
            self._look()
            latest = self._latest
            now = time.monotonic()
            if now >= self._ends:
                raise TimeoutError
            if (
                latest is not None
                and button_flag(latest)
                and now - latest.time <= BUTTON_FLAG_MAX_AGE
                and latest.time > self._used
            ):
                self._used = latest.time
                return
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(LOOK_AGAIN):
                    await self._changed.wait()

    @property
    def window_open(self) -> bool:
        """True within BUTTON_WINDOW seconds of a press that was seen to happen."""
        self._look()
        return self._pressed_at is not None and time.monotonic() - self._pressed_at <= BUTTON_WINDOW
