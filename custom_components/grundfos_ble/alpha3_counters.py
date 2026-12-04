"""Lifetime energy and operating counters of the ALPHA3 (GET only).

Layouts: openHAB's ALPHA3 binding (energy 87/1 type 232, statistics 93/1 type
248 in version 1 or 2) and the grundfos-ble registry. On this exact pump a real
reply (probe of 2026-12-04, compared with GO Remote by the owner) matched:
type 232 v1 / 26 bytes and type 248 v2 / 28 bytes. Anything else is refused.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import struct
from typing import Any

from grundfos_ble.genibus.apdu import Ack, DataClass
from grundfos_ble.genibus.objects import ObjectRef, get_request, parse_get_reply
from grundfos_ble.genibus.telegram import Telegram

from .alpha3_capture import LayoutError

MAX_COUNT = 2**31 - 1  # the pump stores signed 32-bit counters


@dataclass(frozen=True)
class CounterSpec:
    """One fixed counter GET and the reply layouts accepted for it."""

    name: str
    ref: ObjectRef
    object_type: int
    layouts: frozenset[tuple[int, int]]  # accepted (version, size) pairs
    keys: tuple[str, ...]


ENERGY = CounterSpec("alpha3_energy", ObjectRef(87, 1), 232, frozenset({(1, 26)}), ("energy_kwh",))
STATISTICS = CounterSpec(
    "alpha3_statistics",
    ObjectRef(93, 1),
    248,
    frozenset({(1, 20), (2, 28)}),
    ("operating_time_s", "start_count"),
)
COUNTER_READS = (ENERGY, STATISTICS)


def counter_request(spec: CounterSpec) -> Telegram:
    """Only the two fixed GETs; no generic reference."""
    if spec not in COUNTER_READS:
        raise ValueError("request is not in the ALPHA3 counter allowlist")
    return Telegram.request(get_request(spec.ref))


def decode_counter_frame(spec: CounterSpec, frame: bytes) -> dict[str, Any]:
    """Verify framing, ACK, status, type and (version, size); then read the fields."""
    counter_request(spec)
    reply = Telegram.decode_reply(frame)
    apdu = reply.apdu
    if apdu.data_class != DataClass.DATA_OBJECTS or apdu.ack != Ack.OK:
        raise LayoutError("not an acknowledged class-10 reply")
    objects = parse_get_reply(apdu, frame)
    if len(objects) != 1:
        raise LayoutError("expected exactly one object")
    obj = objects[0]
    header = obj.header
    if not obj.ok:
        raise LayoutError(f"object status {header.status}")
    if (
        header.type != spec.object_type
        or (header.version, header.size) not in spec.layouts
        or len(obj.data) != header.size
    ):
        raise LayoutError("unconfirmed object type, version or size")
    if spec is ENERGY:
        joules = struct.unpack(">d", obj.data[:8])[0]
        if not math.isfinite(joules) or joules < 0:
            raise LayoutError("implausible energy value")
        return {"energy_kwh": joules / 3_600_000.0}
    seconds, starts = (
        int.from_bytes(obj.data[8:12], "big", signed=True),
        int.from_bytes(obj.data[0:4], "big", signed=True),
    )
    if not 0 <= seconds <= MAX_COUNT or not 0 <= starts <= MAX_COUNT:
        raise LayoutError("implausible counter value")
    return {"operating_time_s": seconds, "start_count": starts}
