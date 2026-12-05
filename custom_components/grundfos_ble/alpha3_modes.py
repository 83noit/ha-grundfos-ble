"""ALPHA3 control mode changes: one supervised, verified SET per explicit selection.

Never part of ordinary sensor polling. Never initializes remote control, retries a SET,
changes setpoints or restores automatically. Writes only the mode byte of object 86/10
(the single-object approach also used by the openHAB binding). Verified on one pump and
firmware for 14 <-> 15 and 14 <-> 13 (see docs/alpha3.md).
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from grundfos_ble import BleTransport, GrundfosPump
from grundfos_ble.genibus.objects import ObjectStatus, parse_set_reply, set_request
from grundfos_ble.genibus.telegram import Telegram

from .alpha3_capture import (
    STATE_REFS,
    decode_state_frame,
    is_target,
    state_request,
)

# 14<->15 and 14<->13 verified on hardware 2026-12-03/04. 14<->0 (constant pressure) is
# implemented but NOT yet hardware-verified. Other direct changes are deliberately not offered.
STEPS = {
    "to_combined": (14, 15),
    "restore_underfloor": (15, 14),
    "to_radiator": (14, 13),
    "radiator_to_underfloor": (13, 14),
    "to_constant_pressure": (14, 0),
    "constant_pressure_to_underfloor": (0, 14),
    # Implemented for a short, supervised test on 2026-12-04 (not yet hardware-verified):
    # proportional pressure (1) and the constant curve (2), each from and to modes 0 and 14.
    "to_proportional_from_cp": (0, 1),
    "proportional_to_cp": (1, 0),
    "to_proportional_from_underfloor": (14, 1),
    "proportional_to_underfloor": (1, 14),
    "to_constant_curve_from_cp": (0, 2),
    "constant_curve_to_cp": (2, 0),
    "to_constant_curve_from_underfloor": (14, 2),
    "constant_curve_to_underfloor": (2, 14),
}
CONFIRMATION = "ALPHA3 supervised 14-15-14"
SETTLE_READS = 3
"""Reads of the state objects after a positively acknowledged SET before it counts as unclear.

The pump needed a moment to show the constant curve (mode 2) on 2026-12-04; a later GET
confirmed it. Only GETs are repeated, never the SET."""
SETTLE_PAUSE = 2.0
KNOWN_MODES = frozenset({0, 1, 2, 13, 14, 15})
"""Control modes this integration knows how to check; writes of other objects need one of them."""
PRESSURE_MODES = frozenset({0, 1, 13, 14, 15})
"""Modes whose setpoint slot (86/8 float) is a pressure in pascal. In the constant curve
(mode 2) the slot is a speed in rpm (3800 observed)."""


def slot_pressure(mode: int | None, slot: float | None) -> float | None:
    """Return the setpoint slot as pascal, or None when it is not a pressure."""
    return slot if mode in PRESSURE_MODES else None


class TestRefused(ValueError):  # noqa: N818 - public name used by callers and tests
    """No SET was attempted."""


class StateUncertain(RuntimeError):  # noqa: N818 - public name used by callers and tests
    """A SET may have taken effect; do not retry or automatically roll back."""


def build_mode_request(current: bytes, old: int, new: int) -> Telegram:
    """Write only byte 2 of the confirmed 86/10 layout, preserving its sentinel."""
    if (old, new) not in STEPS.values():
        raise TestRefused("only the agreed AUTOADAPT pair is allowed")
    if current != bytes((0, 6, old)) + bytes.fromhex("7fffffff"):
        raise TestRefused("unconfirmed control request layout")
    data = current[:2] + bytes((new,)) + current[3:]
    return Telegram.request(set_request(STATE_REFS[2], 303, 1, data))


async def read_states(
    transport: BleTransport,
    *,
    diagnostic: dict[str, Any] | None = None,
    phase: str = "read_states",
) -> dict[str, Any]:
    """Run serial GETs; any error ends this session, avoiding reply reassignment."""
    values: dict[str, Any] = {}
    if diagnostic is not None:
        diagnostic[phase] = values
    for ref in STATE_REFS:
        if diagnostic is not None:
            diagnostic["phase"] = f"{phase}:{ref}"
        reply = await transport.request(state_request(ref), timeout=10.0)
        if reply.raw is None:
            raise TestRefused("missing original state frame")
        values[str(ref)] = decode_state_frame(ref, reply.raw)
    return values


def check_states(
    states: dict[str, Any], mode: int, *, diagnostic: dict[str, Any] | None = None
) -> None:
    """Keep operation Normal; verify raw source/markers against our real capture.

    Source 1 is an observed baseline, not a proven ALPHA3 'local' enum. The
    operation request's mode can lag the control request: accept only the mode
    itself or its agreed partner in STEPS.
    """
    operation = bytes.fromhex(states["86/6"]["payload_hex"])
    effective = bytes.fromhex(states["86/8"]["payload_hex"])
    control = bytes.fromhex(states["86/10"]["payload_hex"])
    # The request object may lag by one agreed step: the mode itself or a partner.
    allowed_request = {mode} | {
        new if old == mode else old for old, new in STEPS.values() if mode in (old, new)
    }
    checks = {
        "operation_request": operation[:2] == b"\x00\x00" and operation[2] in allowed_request,
        "effective_source": effective[0] == 1,
        "effective_operation": effective[1] == 0,
        "effective_mode": effective[2] == mode,
        "control_request": control == bytes((0, 6, mode)) + bytes.fromhex("7fffffff"),
    }
    failed = [key for key, matches in checks.items() if not matches]
    if failed:
        if diagnostic is not None:
            diagnostic["failed_checks"] = failed
            diagnostic["expected_mode"] = mode
        raise TestRefused("state checks failed: " + ", ".join(failed))


async def verify_identity(transport: BleTransport, expected_source: str | None) -> None:
    """Refuse unless the adapter, identity and firmware match the verified target."""
    if transport.last_source != expected_source:
        raise TestRefused("unexpected Bluetooth adapter")
    pump = GrundfosPump(transport, allow_writes=False)
    identity = await pump.read_identity(strings=False)
    identity = replace(
        identity,
        product_number=await pump.read_string(8),
        model=await pump.read_string(19),
        software_version=await pump.read_string(50),
        ble_software_version=await pump.read_string(58),
    )
    if not is_target(identity):
        raise TestRefused("identity or firmware differs")


async def verify_after_disconnect(
    transport: BleTransport,
    *,
    expected_source: str | None,
    mode: int,
    diagnostic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify on a new connection, GET only; snapshot is not a long-term autonomy proof."""
    diagnostic = {} if diagnostic is None else diagnostic
    try:
        async with asyncio.timeout(60):
            diagnostic["phase"] = "reconnect"
            await transport.connect()
            diagnostic["phase"] = "reconnect_identity"
            await verify_identity(transport, expected_source)
            states = await read_states(transport, diagnostic=diagnostic, phase="after_reconnect")
            diagnostic["phase"] = "check_after_reconnect"
            check_states(states, mode, diagnostic=diagnostic)
            return states
    finally:
        try:
            async with asyncio.timeout(5):
                await transport.disconnect()
            diagnostic["reconnect_disconnect_confirmed"] = True
        except Exception as err:
            diagnostic["reconnect_disconnect_error"] = type(err).__name__
            raise


async def run_mode_step(
    transport: BleTransport,
    *,
    expected_source: str | None,
    step: str,
    confirmation: str,
    diagnostic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify exact identity, read baseline, send at most one SET and read back.

    Caller owns exclusive polling pause and one-shot gate. A successful return
    verifies one snapshot, not autonomous operation after disconnect. A separate
    read-only session must verify persistence before the reverse step.
    """
    if confirmation != CONFIRMATION or step not in STEPS or not expected_source:
        raise TestRefused("explicit test confirmation, step and adapter required")
    old, new = STEPS[step]
    diagnostic = {} if diagnostic is None else diagnostic
    diagnostic.update(step=step, set_attempted=False, ack_confirmed=False)
    attempted = False
    try:
        async with asyncio.timeout(90):
            diagnostic["phase"] = "connect"
            await transport.connect()
            diagnostic["phase"] = "identity"
            await verify_identity(transport, expected_source)
            before = await read_states(transport, diagnostic=diagnostic, phase="before")
            diagnostic["phase"] = "check_before"
            check_states(before, old, diagnostic=diagnostic)
            diagnostic["phase"] = "build_set"
            request = build_mode_request(bytes.fromhex(before["86/10"]["payload_hex"]), old, new)
            attempted = True  # Never retry, even if sending/ACK raises.
            diagnostic.update(phase="set_ack", set_attempted=True)
            reply = await transport.request(request, timeout=10.0)
            if reply.raw is None:
                raise StateUncertain("missing SET acknowledgement frame")  # noqa: TRY301 - mapped by except below
            ack = Telegram.decode_reply(reply.raw)
            status = parse_set_reply(ack.apdu, reply.raw)
            diagnostic["ack_status"] = int(status)
            if status != ObjectStatus.OK:
                raise StateUncertain("SET was not positively acknowledged")  # noqa: TRY301 - mapped by except below
            diagnostic["ack_confirmed"] = True
            after = await read_states(transport, diagnostic=diagnostic, phase="after")
            diagnostic["phase"] = "check_after"
            for attempt in range(SETTLE_READS):
                try:
                    check_states(after, new, diagnostic=diagnostic)
                    break
                except TestRefused:
                    if attempt == SETTLE_READS - 1:
                        raise
                    await asyncio.sleep(SETTLE_PAUSE)
                    after = await read_states(transport, diagnostic=diagnostic, phase="after")
                    diagnostic["phase"] = "check_after"
            return {
                "step": step,
                "before": before,
                "after": after,
                "verified_in_session": True,
                "disconnect_verified": False,
            }
    except asyncio.CancelledError:
        # Cancellation still propagates; the caller's gate is already locked.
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
            if attempted:
                raise StateUncertain("disconnect not confirmed; use GO Remote") from None
            raise
