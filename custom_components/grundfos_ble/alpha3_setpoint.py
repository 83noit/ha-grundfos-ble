"""ALPHA3 constant-pressure setpoint: GET of the pump's own limits and setpoint, one guarded SET.

Objects (read from the verified pump on 2026-12-04, layouts as in the ALPHA2 GO profile of
grundfos-ble): 86/15 holds the factory limits of constant pressure (type 301, seven floats:
default, minimum, maximum, resulting minimum, kp, ti, td) and 86/16 the user setpoint (type 302:
u16 feedback id, float setpoint, then kp, ti, td). Pressures are pascal.

The limits for a write always come from a fresh read of this pump, never from constants.
A write changes only the four setpoint bytes of 86/16 and keeps every other byte.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import struct
from typing import Any

from grundfos_ble import BleTransport
from grundfos_ble.genibus.apdu import Ack, DataClass
from grundfos_ble.genibus.objects import (
    ObjectRef,
    ObjectStatus,
    get_request,
    parse_get_reply,
    parse_set_reply,
    set_request,
)
from grundfos_ble.genibus.telegram import Telegram

from .alpha3_capture import LayoutError
from .alpha3_modes import (
    StateUncertain,
    TestRefused,
    check_states,
    read_states,
    verify_identity,
)

PA_PER_M = 9804.0
"""Pascal per metre of head.

Inferred, not confirmed against GO Remote: the pump's own constant-pressure limits are exactly
1.5, 3.0 and 4.5 m at this factor (14706, 29412 and 44118 Pa). The difference to g x 1000 is
0.03 %, far below the pump's resolution.
"""

SETPOINT_MODES = (14, 0)
"""Control modes in which the stored setpoint may be written: underfloor AUTOADAPT (where the
value is only stored) and constant pressure (where it takes effect at once)."""


@dataclass(frozen=True)
class SetpointSpec:
    """One fixed GET and its exact layout."""

    name: str
    ref: ObjectRef
    object_type: int
    size: int
    keys: tuple[str, ...]


CP_LIMITS = SetpointSpec(
    "alpha3_cp_limits",
    ObjectRef(86, 15),
    301,
    28,
    ("cp_limit_default_pa", "cp_limit_min_pa", "cp_limit_max_pa"),
)
CP_SETPOINT = SetpointSpec("alpha3_cp_setpoint", ObjectRef(86, 16), 302, 18, ("cp_setpoint_pa",))
CP_READS = (CP_LIMITS, CP_SETPOINT)
CP_KEYS = ("cp_limit_default_pa", "cp_limit_min_pa", "cp_limit_max_pa", "cp_setpoint_pa")


def cp_request(spec: SetpointSpec) -> Telegram:
    """Build one of the two fixed GETs; never an arbitrary reference."""
    if spec not in CP_READS:
        raise ValueError("request is not in the ALPHA3 setpoint allowlist")
    return Telegram.request(get_request(spec.ref))


def _floats(data: bytes, offsets: tuple[int, ...]) -> list[float]:
    values = [struct.unpack(">f", data[offset : offset + 4])[0] for offset in offsets]
    if not all(math.isfinite(value) for value in values):
        raise LayoutError("non-finite float in setpoint object")
    return values


def decode_cp_frame(spec: SetpointSpec, frame: bytes) -> dict[str, Any]:
    """Verify framing, ACK, status, type, version and size; return the payload and floats."""
    cp_request(spec)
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
    if (header.type, header.version, header.size) != (spec.object_type, 1, spec.size) or len(
        obj.data
    ) != spec.size:
        raise LayoutError("unconfirmed object type, version or size")
    if spec is CP_LIMITS:
        default, minimum, maximum = _floats(obj.data, (0, 4, 8))
        if not 0 < minimum <= default <= maximum:
            raise LayoutError("implausible limits")
        return {
            "payload_hex": obj.data.hex(),
            "cp_limit_default_pa": default,
            "cp_limit_min_pa": minimum,
            "cp_limit_max_pa": maximum,
        }
    (setpoint,) = _floats(obj.data, (2,))
    if setpoint <= 0:
        raise LayoutError("implausible setpoint")
    return {"payload_hex": obj.data.hex(), "cp_setpoint_pa": setpoint}


async def read_cp(
    transport: BleTransport,
    *,
    diagnostic: dict[str, Any] | None = None,
    phase: str = "read_cp",
) -> dict[str, Any]:
    """Read limits and setpoint serially; any error ends the session."""
    values: dict[str, Any] = {}
    if diagnostic is not None:
        diagnostic[phase] = values
    for spec in CP_READS:
        if diagnostic is not None:
            diagnostic["phase"] = f"{phase}:{spec.ref}"
        reply = await transport.request(cp_request(spec), timeout=10.0)
        if reply.raw is None:
            raise TestRefused("missing original setpoint frame")
        values[str(spec.ref)] = decode_cp_frame(spec, reply.raw)
    return values


def flat_cp(cp: dict[str, Any]) -> dict[str, float]:
    """Return the four floats of a read_cp result under their coordinator keys."""
    limits, setpoint = cp[str(CP_LIMITS.ref)], cp[str(CP_SETPOINT.ref)]
    return {
        "cp_limit_default_pa": limits["cp_limit_default_pa"],
        "cp_limit_min_pa": limits["cp_limit_min_pa"],
        "cp_limit_max_pa": limits["cp_limit_max_pa"],
        "cp_setpoint_pa": setpoint["cp_setpoint_pa"],
    }


def build_setpoint_request(current: bytes, new_pa: float, limits: dict[str, Any]) -> Telegram:
    """Change only the setpoint float of 86/16, inside the pump's own limits."""
    if len(current) != CP_SETPOINT.size:
        raise TestRefused("unconfirmed setpoint layout")
    if not math.isfinite(new_pa):
        raise TestRefused("setpoint is not a number")
    if not limits["cp_limit_min_pa"] <= new_pa <= limits["cp_limit_max_pa"]:
        raise TestRefused("setpoint outside the pump's own limits")
    data = current[:2] + struct.pack(">f", new_pa) + current[6:]
    return Telegram.request(set_request(CP_SETPOINT.ref, CP_SETPOINT.object_type, 1, data))


def check_cp_readback(
    cp: dict[str, Any], expected_payload_hex: str, expected_limits_hex: str | None = None
) -> None:
    """Require the exact bytes written and, when given, unchanged limits."""
    if cp[str(CP_SETPOINT.ref)]["payload_hex"] != expected_payload_hex:
        raise TestRefused("setpoint readback differs from the written value")
    if (
        expected_limits_hex is not None
        and cp[str(CP_LIMITS.ref)]["payload_hex"] != expected_limits_hex
    ):
        raise TestRefused("the pump's limits changed")


async def run_setpoint_step(
    transport: BleTransport,
    *,
    expected_source: str | None,
    new_pa: float,
    diagnostic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify identity and state, send at most one SET of 86/16 and read everything back.

    Caller owns the exclusive session, the persistent lock and the log. Nothing is retried.
    """
    if not expected_source:
        raise TestRefused("adapter required")
    diagnostic = {} if diagnostic is None else diagnostic
    diagnostic.update(step="setpoint", set_attempted=False, ack_confirmed=False)
    attempted = False
    try:
        async with asyncio.timeout(90):
            diagnostic["phase"] = "connect"
            await transport.connect()
            diagnostic["phase"] = "identity"
            await verify_identity(transport, expected_source)
            before = await read_states(transport, diagnostic=diagnostic, phase="before")
            mode = before["86/8"]["byte_2"]
            if mode not in SETPOINT_MODES:
                raise TestRefused("setpoint can only be written in modes 14 and 0")  # noqa: TRY301 - mapped by except below
            diagnostic["phase"] = "check_before"
            check_states(before, mode, diagnostic=diagnostic)
            before_cp = await read_cp(transport, diagnostic=diagnostic, phase="before_cp")
            diagnostic["phase"] = "build_set"
            request = build_setpoint_request(
                bytes.fromhex(before_cp[str(CP_SETPOINT.ref)]["payload_hex"]),
                new_pa,
                before_cp[str(CP_LIMITS.ref)],
            )
            expected_hex = request.apdu.data[9:].hex()  # data after reference (3) and header (6)
            attempted = True  # Never retry, even if sending or the ACK raises.
            diagnostic.update(phase="set_ack", set_attempted=True)
            reply = await transport.request(request, timeout=10.0)
            if reply.raw is None:
                raise StateUncertain("missing SET acknowledgement frame")  # noqa: TRY301
            status = parse_set_reply(Telegram.decode_reply(reply.raw).apdu, reply.raw)
            diagnostic["ack_status"] = int(status)
            if status != ObjectStatus.OK:
                raise StateUncertain("SET was not positively acknowledged")  # noqa: TRY301
            diagnostic["ack_confirmed"] = True
            after_cp = await read_cp(transport, diagnostic=diagnostic, phase="after_cp")
            diagnostic["phase"] = "check_after_cp"
            check_cp_readback(after_cp, expected_hex, before_cp[str(CP_LIMITS.ref)]["payload_hex"])
            after = await read_states(transport, diagnostic=diagnostic, phase="after")
            diagnostic["phase"] = "check_after"
            check_states(after, mode, diagnostic=diagnostic)
            return {
                "step": "setpoint",
                "mode": mode,
                "expected_payload_hex": expected_hex,
                "before": before,
                "before_cp": before_cp,
                "after": after,
                "after_cp": after_cp,
                "verified_in_session": True,
                "disconnect_verified": False,
            }
    except asyncio.CancelledError:
        raise
    except Exception as err:
        diagnostic["cause_type"] = type(err).__name__
        if attempted:
            raise StateUncertain(
                f"state unclear after SET ({type(err).__name__}); use GO Remote"
            ) from None
        raise TestRefused(f"no SET attempted ({type(err).__name__})") from None
    finally:
        try:
            async with asyncio.timeout(5):
                await transport.disconnect()
            diagnostic["disconnect_confirmed"] = True
        except Exception as err:
            diagnostic["disconnect_error"] = type(err).__name__
            raise


async def verify_setpoint_after_disconnect(
    transport: BleTransport,
    *,
    expected_source: str | None,
    mode: int,
    expected_payload_hex: str,
    diagnostic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read state and setpoint again on a new connection; GET only."""
    diagnostic = {} if diagnostic is None else diagnostic
    try:
        async with asyncio.timeout(60):
            diagnostic["phase"] = "reconnect"
            await transport.connect()
            diagnostic["phase"] = "reconnect_identity"
            await verify_identity(transport, expected_source)
            states = await read_states(transport, diagnostic=diagnostic, phase="after_reconnect")
            cp = await read_cp(transport, diagnostic=diagnostic, phase="after_reconnect_cp")
            diagnostic["phase"] = "check_after_reconnect"
            check_states(states, mode, diagnostic=diagnostic)
            check_cp_readback(cp, expected_payload_hex)
            return {"states": states, "cp": cp}
    finally:
        try:
            async with asyncio.timeout(5):
                await transport.disconnect()
            diagnostic["reconnect_disconnect_confirmed"] = True
        except Exception as err:
            diagnostic["reconnect_disconnect_error"] = type(err).__name__
            raise
