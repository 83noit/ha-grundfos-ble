"""ALPHA3 automatic night setback: read-only status (GET only).

Object 90/8, type 333 v1, one byte: 0 = off, 1 = on (ALPHA2 GO profile of grundfos-ble). On the
verified pump the object answered `00` while GO Remote showed the switch "Automatische
Nachtabsenkung" off (2026-12-04), which confirms the meaning of the zero. A value of 1 has not
been seen on this pump. Nothing here writes the object.
"""

from __future__ import annotations

from grundfos_ble.genibus.apdu import Ack, DataClass
from grundfos_ble.genibus.objects import ObjectRef, get_request, parse_get_reply
from grundfos_ble.genibus.telegram import Telegram

from .alpha3_capture import LayoutError

AUTONIGHT_REF = ObjectRef(90, 8)
AUTONIGHT_KEY = "autonight"


def autonight_request() -> Telegram:
    """Build the one fixed GET."""
    return Telegram.request(get_request(AUTONIGHT_REF))


def decode_autonight_frame(frame: bytes) -> dict[str, str]:
    """Verify framing, ACK, status, type 333 v1, one byte of 0 or 1; return "on" or "off"."""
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
    if (header.type, header.version, header.size) != (333, 1, 1) or len(obj.data) != 1:
        raise LayoutError("unconfirmed object type, version or size")
    if obj.data[0] not in (0, 1):
        raise LayoutError("unexpected night setback value")
    return {AUTONIGHT_KEY: "on" if obj.data[0] else "off"}
