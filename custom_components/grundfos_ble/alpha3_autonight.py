"""ALPHA3 automatic night setback: status (GET) and one guarded SET.

Object 90/8, type 333 v1, one byte: 0 = off, 1 = on (ALPHA2 GO profile of grundfos-ble). On the
verified pump the object answered `00` while GO Remote showed the switch "Automatische
Nachtabsenkung" off (2026-12-04), which confirms the meaning of the zero. A value of 1 has not
been seen on this pump. A write changes only this one byte, after the state objects and the
current value were read, and is read back; nothing is retried.
"""

from __future__ import annotations

import asyncio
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
    KNOWN_MODES,
    SETTLE_PAUSE,
    SETTLE_READS,
    StateUncertain,
    TestRefused,
    check_states,
    read_states,
    verify_identity,
)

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


async def read_autonight(
    transport: BleTransport,
    *,
    diagnostic: dict[str, Any] | None = None,
    phase: str = "read_autonight",
) -> str:
    """Read the status ("on" or "off") with one GET."""
    if diagnostic is not None:
        diagnostic["phase"] = phase
    reply = await transport.request(autonight_request(), timeout=10.0)
    if reply.raw is None:
        raise TestRefused("missing original night setback frame")
    return decode_autonight_frame(reply.raw)[AUTONIGHT_KEY]


def build_autonight_request(current: str, enabled: bool) -> Telegram:
    """Write only the one status byte; the current value must be known."""
    if current not in ("on", "off"):
        raise TestRefused("unconfirmed night setback status")
    return Telegram.request(set_request(AUTONIGHT_REF, 333, 1, bytes((1 if enabled else 0,))))


async def run_autonight_step(
    transport: BleTransport,
    *,
    expected_source: str | None,
    enabled: bool,
    diagnostic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify identity and state, send at most one SET of 90/8 and read it back.

    Caller owns the exclusive session, the persistent lock and the log. Nothing is retried.
    """
    if not expected_source:
        raise TestRefused("adapter required")
    label = "on" if enabled else "off"
    diagnostic = {} if diagnostic is None else diagnostic
    diagnostic.update(step="autonight", set_attempted=False, ack_confirmed=False)
    attempted = False
    try:
        async with asyncio.timeout(90):
            diagnostic["phase"] = "connect"
            await transport.connect()
            diagnostic["phase"] = "identity"
            await verify_identity(transport, expected_source)
            before = await read_states(transport, diagnostic=diagnostic, phase="before")
            mode = before["86/8"]["byte_2"]
            diagnostic["phase"] = "check_before"
            if mode not in KNOWN_MODES:
                raise TestRefused("unknown control mode")  # noqa: TRY301 - mapped by except below
            check_states(before, mode, diagnostic=diagnostic)
            old = await read_autonight(transport, diagnostic=diagnostic, phase="before_autonight")
            if old == label:
                raise TestRefused("already in that state")  # noqa: TRY301 - mapped by except below
            diagnostic["phase"] = "build_set"
            request = build_autonight_request(old, enabled)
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
            now = await read_autonight(transport, diagnostic=diagnostic, phase="after_autonight")
            for _ in range(SETTLE_READS - 1):
                if now == label:
                    break
                await asyncio.sleep(SETTLE_PAUSE)
                now = await read_autonight(
                    transport, diagnostic=diagnostic, phase="after_autonight"
                )
            diagnostic["phase"] = "check_after_autonight"
            if now != label:
                raise TestRefused("night setback readback differs from the written value")  # noqa: TRY301
            after = await read_states(transport, diagnostic=diagnostic, phase="after")
            diagnostic["phase"] = "check_after"
            check_states(after, mode, diagnostic=diagnostic)
            return {
                "step": "autonight",
                "mode": mode,
                "old": old,
                "new": label,
                "before": before,
                "after": after,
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


async def verify_autonight_after_disconnect(
    transport: BleTransport,
    *,
    expected_source: str | None,
    mode: int,
    enabled: bool,
    diagnostic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read state and the status again on a new connection; GET only."""
    diagnostic = {} if diagnostic is None else diagnostic
    try:
        async with asyncio.timeout(60):
            diagnostic["phase"] = "reconnect"
            await transport.connect()
            diagnostic["phase"] = "reconnect_identity"
            await verify_identity(transport, expected_source)
            states = await read_states(transport, diagnostic=diagnostic, phase="after_reconnect")
            status = await read_autonight(
                transport, diagnostic=diagnostic, phase="after_reconnect_autonight"
            )
            diagnostic["phase"] = "check_after_reconnect"
            check_states(states, mode, diagnostic=diagnostic)
            if status != ("on" if enabled else "off"):
                raise TestRefused("night setback differs after reconnect")
            return {"states": states, "autonight": status}
    finally:
        try:
            async with asyncio.timeout(5):
                await transport.disconnect()
            diagnostic["reconnect_disconnect_confirmed"] = True
        except Exception as err:
            diagnostic["reconnect_disconnect_error"] = type(err).__name__
            raise
