"""ALPHA3 active alarms and warnings (GET only).

Objects 88/0 (alarms) and 88/11 (warnings), type 233: a zero-terminated array of 16-bit codes
(ALPHA2 GO profile of grundfos-ble). On the verified pump both answer type 233 v1 with two
bytes, `0000`, meaning no active code. A reply with codes has **not** been observed on this
pump, so non-zero codes are reported raw and are not translated into text.
"""

from __future__ import annotations

from dataclasses import dataclass

from grundfos_ble.genibus.apdu import Ack, DataClass
from grundfos_ble.genibus.objects import ObjectRef, get_request, parse_get_reply
from grundfos_ble.genibus.telegram import Telegram

from .alpha3_capture import LayoutError

MAX_CODES = 16


@dataclass(frozen=True)
class FaultSpec:
    """One fixed GET."""

    name: str
    ref: ObjectRef
    count_key: str
    codes_key: str


ALARMS = FaultSpec("alpha3_alarms", ObjectRef(88, 0), "alarm_count", "alarm_codes")
WARNINGS = FaultSpec("alpha3_warnings", ObjectRef(88, 11), "warning_count", "warning_codes")
FAULT_READS = (ALARMS, WARNINGS)
FAULT_KEYS = ("alarm_count", "alarm_codes", "warning_count", "warning_codes")


def fault_request(spec: FaultSpec) -> Telegram:
    """Build one of the two fixed GETs; never an arbitrary reference."""
    if spec not in FAULT_READS:
        raise ValueError("request is not in the ALPHA3 fault allowlist")
    return Telegram.request(get_request(spec.ref))


def decode_fault_frame(spec: FaultSpec, frame: bytes) -> dict[str, object]:
    """Verify framing, ACK, status, type 233 v1 and an even size; return the active codes."""
    fault_request(spec)
    apdu = Telegram.decode_reply(frame).apdu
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
        header.type != 233
        or header.version != 1
        or header.size != len(obj.data)
        or header.size < 2
        or header.size % 2
        or header.size > 2 * MAX_CODES
    ):
        raise LayoutError("unconfirmed object type, version or size")
    codes: list[int] = []
    for offset in range(0, header.size, 2):
        code = int.from_bytes(obj.data[offset : offset + 2], "big")
        if code == 0:
            break  # zero terminates the list
        codes.append(code)
    return {spec.count_key: len(codes), spec.codes_key: codes}
