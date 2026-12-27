"""Turns at the radio: pumps behind one proxy connect one after another.

Each pump has its own coordinator, but they often share one adapter or proxy, which connects to
one device at a time and has few connection slots. Home Assistant picks the path only when a
connection is made, so a pump's turn covers every adapter and proxy that could connect to it at
that moment. Pumps that have none in common don't wait for each other.

The queue is a courtesy, not a lock that anything relies on. A turn is exclusive for at most
:data:`TURN_LIMIT` seconds while others wait; then the next one goes ahead beside it. So a pump
that hangs can hold up the others only that long.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
import contextlib
from dataclasses import dataclass, field
from enum import Enum
import logging
from typing import Final

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

TURN_LIMIT: Final = 20.0
"""Seconds a turn stays exclusive while others wait: well above a normal reading, and as long as a
connection that times out twice."""
CHANGE_HEAD_START: Final = 60.0
"""Seconds of waiting a change is credited with: it goes ahead of the readings that queued up to
this long before it, and not of older ones, so that no reading waits for ever."""
PAIRING_LIMIT: Final = 90.0
"""Most seconds readings hold off while a pump is being paired."""


class Purpose(Enum):
    """What a turn is for."""

    READING = "reading"
    CHANGE = "change"
    """Something a person or an automation waits for."""


type Reach = Callable[[], frozenset[str]]
"""Says which adapters and proxies could connect to a pump now. None at all means unknown."""


def _meet(one: frozenset[str], other: frozenset[str]) -> bool:
    """Whether two pumps could end up on one radio; an unknown one could be on any."""
    return not one or not other or not one.isdisjoint(other)


@dataclass(slots=True, eq=False)
class Turn:
    """One turn, waiting or under way."""

    purpose: Purpose
    reach: Reach
    ready: Callable[[], bool]
    """Whether the pump can be connected to now, or something else is still connected to it."""
    rank: float
    """When it was asked for, less its head start: the lowest goes first."""
    granted: asyncio.Future[None] = field(repr=False)
    radios: frozenset[str] = frozenset()
    """What it covers, from the moment it starts."""
    since: float = 0.0


class Radio:
    """Hands out the turns."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        """Start with nobody waiting."""
        self._loop = loop
        self._running: list[Turn] = []
        """The turns under way that others still wait for."""
        self._waiting: list[Turn] = []
        self._pairings: dict[object, tuple[Reach, float]] = {}
        """Running pairings, each with the time until which it holds the readings off."""
        self._timer: asyncio.TimerHandle | None = None

    async def acquire(
        self, purpose: Purpose, reach: Reach, ready: Callable[[], bool] = lambda: True
    ) -> Turn:
        """Wait for a turn; it has to be given back with :meth:`release`.

        While ``ready`` says no, it keeps its place but holds nobody up. Whoever makes it say yes
        again calls :meth:`look_again`.
        """
        now = self._loop.time()
        head_start = CHANGE_HEAD_START if purpose is Purpose.CHANGE else 0.0
        turn = Turn(purpose, reach, ready, now - head_start, self._loop.create_future())
        self._waiting.append(turn)
        self._next()
        try:
            await turn.granted
        except asyncio.CancelledError:
            self.release(turn)
            raise
        return turn

    @callback
    def release(self, turn: Turn) -> None:
        """Give a turn back, or stop waiting for it."""
        for turns in (self._waiting, self._running):
            if turn in turns:
                turns.remove(turn)
        self._next()

    @contextlib.asynccontextmanager
    async def turn(
        self, purpose: Purpose, reach: Reach, ready: Callable[[], bool] = lambda: True
    ) -> AsyncIterator[None]:
        """Hold a turn for the length of the block."""
        turn = await self.acquire(purpose, reach, ready)
        try:
            yield
        finally:
            self.release(turn)

    @callback
    def look_again(self) -> None:
        """See whether a turn can start, as a pump is free again."""
        self._next()

    @contextlib.contextmanager
    def pairing(self, reach: Reach) -> Iterator[None]:
        """Hold off the readings that haven't started, for PAIRING_LIMIT seconds at most.

        Pairing itself waits for nobody: the pump accepts it for only about three seconds.
        """
        key = object()
        self._pairings[key] = (reach, self._loop.time() + PAIRING_LIMIT)
        try:
            yield
        finally:
            del self._pairings[key]
            self._next()

    @callback
    def _next(self) -> None:
        """Start every turn whose time has come, or come back when the first one's will.

        Who goes first keeps its place: a later one may pass it only if they share no radio, or
        while it is held off by a pairing or its own pump is still busy.
        """
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        now = self._loop.time()
        pairings = [(reach(), until) for reach, until in self._pairings.values() if until > now]
        ahead: list[frozenset[str]] = []
        due: list[float] = []
        # A cancelled one stays listed until its task has run.
        waiting = [t for t in self._waiting if not t.granted.done()]
        for turn in sorted(waiting, key=lambda t: t.rank):
            if not turn.ready():
                continue
            radios = turn.reach()
            quiet = [until for other, until in pairings if _meet(radios, other)]
            if quiet and turn.purpose is Purpose.READING:
                due.append(max(quiet))
                continue
            if any(_meet(radios, other) for other in ahead):
                ahead.append(radios)
                continue  # looked at again when the one ahead has started and ended
            blocking = [t for t in self._running if _meet(radios, t.radios)]
            free_at = max((t.since + TURN_LIMIT for t in blocking), default=now)
            if free_at > now:
                due.append(free_at)
                ahead.append(radios)
                continue
            for late in blocking:
                _LOGGER.debug("A %s takes long; the next goes ahead", late.purpose.value)
                self._running.remove(late)
            self._waiting.remove(turn)
            turn.radios = radios
            turn.since = now
            self._running.append(turn)
            turn.granted.set_result(None)
        if due:
            self._timer = self._loop.call_at(min(due), self._next)


DATA_RADIO: HassKey[Radio] = HassKey(f"{DOMAIN}_radio")


@callback
def async_get_radio(hass: HomeAssistant) -> Radio:
    """Return the one queue all pumps share."""
    if DATA_RADIO not in hass.data:
        hass.data[DATA_RADIO] = Radio(hass.loop)
    return hass.data[DATA_RADIO]


def reach_of(hass: HomeAssistant, address: str) -> Reach:
    """Return what tells which adapters and proxies could connect to the pump at ``address``."""

    @callback
    def reach() -> frozenset[str]:
        return frozenset(
            device.scanner.source
            for device in bluetooth.async_scanner_devices_by_address(
                hass, address, connectable=True
            )
        )

    return reach
