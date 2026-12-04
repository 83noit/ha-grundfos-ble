"""One read-only ALPHA3 snapshot, using the existing adapter bond."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from grundfos_ble import BleTransport, GrundfosPump

from .alpha3_capture import (
    READS,
    STATE_REFS,
    LayoutError,
    decode_frame,
    decode_state_frame,
    is_target,
    request_for,
    state_request,
)
from .alpha3_counters import COUNTER_READS, counter_request, decode_counter_frame


async def read_snapshot(
    transport: BleTransport,
    *,
    expected_source: str | None = None,
    include_states: bool = False,
    include_counters: bool = False,
) -> dict[str, Any]:
    """Connect, verify identity, read two objects and always disconnect.

    No new-bond agent, bond deletion, pump settings, SETs or retries. Identity
    reads omit serial number and the owner's name. A partial poll is discarded.
    """
    try:
        async with asyncio.timeout(40):
            await transport.connect()
            if expected_source is not None and transport.last_source != expected_source:
                raise ValueError("connection used an unexpected Bluetooth adapter")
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
                raise ValueError("ALPHA3 identity or firmware changed")
            values: dict[str, Any] = {}
            for read_spec in READS:
                reply = await transport.request(request_for(read_spec), timeout=10.0)
                if reply.raw is None:
                    raise ValueError("missing original telemetry frame")
                values.update(decode_frame(read_spec, reply.raw))
            if include_states:
                states: dict[str, Any] = {}
                for ref in STATE_REFS:
                    reply = await transport.request(state_request(ref), timeout=10.0)
                    if reply.raw is None:
                        raise ValueError("missing original state frame")
                    states[str(ref)] = decode_state_frame(ref, reply.raw)
                values["states"] = states
                effective = states["86/8"]
                values.update(
                    control_mode_code=effective["byte_2"],
                    operation_mode_code=effective["byte_1"],
                    control_source_code=effective["byte_0"],
                )
            if include_counters:
                for counter_spec in COUNTER_READS:
                    reply = await transport.request(counter_request(counter_spec), timeout=10.0)
                    if reply.raw is None:
                        raise ValueError("missing original counter frame")
                    try:
                        values.update(decode_counter_frame(counter_spec, reply.raw))
                    except LayoutError:
                        # Unexpected layout: keep the rest of the poll.
                        values.update(dict.fromkeys(counter_spec.keys))
            values["last_success"] = datetime.now(UTC)
            return values
    finally:
        # Also executed for connection failures, timeout, cancellation and unload.
        async with asyncio.timeout(5):
            await transport.disconnect()
