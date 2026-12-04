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
    (
        "operating_time_s",
        "start_count",
        "starts_last_hour",
        "starts_last_24h",
        "running_time_24h_s",
        "last_cycle_s",
        "power_ups",
        "power_on_time_s",
    ),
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
    data = obj.data

    def u32(offset: int) -> int:
        return int.from_bytes(data[offset : offset + 4], "big", signed=True)

    values = {
        "operating_time_s": u32(8),
        "start_count": u32(0),
        # Layout of the further fields: ALPHA2 GO profile of grundfos-ble. Not shown in
        # GO Remote, so only checked for plausibility against this pump's real answer.
        "starts_last_hour": int.from_bytes(data[4:6], "big"),
        "starts_last_24h": int.from_bytes(data[6:8], "big"),
        "running_time_24h_s": u32(12),
        "last_cycle_s": u32(16),
    }
    if header.version >= 2:
        values["power_ups"] = u32(20)
        values["power_on_time_s"] = u32(24)
    if any(not 0 <= value <= MAX_COUNT for value in values.values()):
        raise LayoutError("implausible counter value")
    return values
