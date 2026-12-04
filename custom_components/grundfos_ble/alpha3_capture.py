"""Experimental ALPHA3 capture and offline decoder; no pairing or SET operations.

Object references/layouts: ESPHome's standard alpha3 component, alpha3.h/.cpp.
Protocol facts are independently expressed using grundfos-ble 0.6.0's parser.
Telemetry layouts match a saved target-firmware capture; GO comparison is pending.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
from typing import Any

from grundfos_ble import GrundfosError, Identity, Recorder
from grundfos_ble.genibus.apdu import Ack, DataClass
from grundfos_ble.genibus.objects import (
    ObjectRef,
    get_request,
    parse_get_reply,
    read_f32,
)
from grundfos_ble.genibus.telegram import Telegram


@dataclass(frozen=True)
class ReadSpec:
    """One fixed GET and its expected response layout."""

    name: str
    ref: ObjectRef
    object_type: int
    version: int
    size: int
    fields: tuple[tuple[str, int, float], ...]


FLOW_HEAD = ReadSpec(
    "alpha3_flow_head",
    ObjectRef(93, 289),
    304,
    1,
    24,
    (("flow_m3h", 0, 3600.0), ("head_m", 4, 0.0001)),
)
MOTOR = ReadSpec(
    "alpha3_motor",
    ObjectRef(87, 69),
    256,
    1,
    37,
    (
        ("voltage_v", 0, 1.0),
        ("current_a", 8, 1.0),
        ("power_w", 12, 1.0),
        ("speed_rpm", 20, 1.0),
    ),
)
READS = (FLOW_HEAD, MOTOR)
STATE_REFS = (ObjectRef(86, 6), ObjectRef(86, 8), ObjectRef(86, 10))


class LayoutError(ValueError):
    """The reply is not the exact experimental layout we can interpret."""


def is_target(identity: Identity) -> bool:
    """Restrict live capture to the exact identity already observed locally."""
    return (
        (identity.family, identity.type) == (52, 1)
        and identity.product_number == "99371929"
        and identity.model == "6m GSC ALPHA3 B"
        and identity.software_version == "99365052V01.00.06.00429"
        and identity.ble_software_version == "99365068V03.00.06.00001"
    )


def request_for(spec: ReadSpec) -> Telegram:
    """Build only an allowlisted ALPHA3 GET; never accept arbitrary references."""
    if spec not in READS:
        raise ValueError("request is not in the ALPHA3 read allowlist")
    return Telegram.request(get_request(spec.ref))


def decode_frame(spec: ReadSpec, frame: bytes) -> dict[str, float | None]:
    """Verify framing/CRC, class, ACK, status, type, version and exact payload size.

    Returns candidate readings, not verified HA sensor states. The head scaling
    follows ESPHome and requires comparison with GO Remote on the actual pump.
    """
    request_for(spec)
    reply = Telegram.decode_reply(frame)
    apdu = reply.apdu
    if apdu.data_class != DataClass.DATA_OBJECTS or apdu.ack != Ack.OK:
        raise LayoutError("not an acknowledged class-10 reply")
    objects = parse_get_reply(apdu, frame)
    if len(objects) != 1:
        raise LayoutError("expected exactly one object")
    obj = objects[0]
    if not obj.ok:
        raise LayoutError(f"object status {obj.header.status}")
    if (obj.header.type, obj.header.version, obj.header.size) != (
        spec.object_type,
        spec.version,
        spec.size,
    ):
        raise LayoutError("unconfirmed object type, version or size")
    values = {}
    for key, offset, factor in spec.fields:
        value = read_f32(obj.data, offset)
        if value is not None:
            value *= factor
            if not math.isfinite(value) or value < 0:
                value = None
        values[key] = value
    return values


async def capture_alpha3(recorder: Recorder, identity: Identity) -> dict[str, str]:
    """Record the two fixed GETs on an already authenticated connection.

    No scan, connect, pair, reset, bond removal, generic probe or parameter write.
    A timeout closes the transport in grundfos-ble; no later request is then sent.
    Wrong layouts are kept in the recorder and never interpreted as measurements.
    """
    if not is_target(identity):
        raise ValueError("capture refused: target identity or firmware differs")
    outcomes = {}
    recorder.recording = True
    for spec in READS:
        if not recorder.is_connected:
            break
        recorder.label = spec.name
        try:
            reply = await recorder.request(request_for(spec), timeout=10.0)
            if reply.raw is None:
                raise LayoutError("missing original frame")  # noqa: TRY301 - caught below, recorded as outcome
            decode_frame(spec, reply.raw)
        except (GrundfosError, LayoutError) as err:
            # Keep diagnostics free of exception text that might contain addresses.
            outcomes[spec.name] = type(err).__name__
        else:
            outcomes[spec.name] = "layout_matches_unverified"
    return outcomes


def state_request(ref: ObjectRef) -> Telegram:
    """Only the three diagnostic state GETs; no generic request interface."""
    if ref not in STATE_REFS:
        raise ValueError("request is not in the ALPHA3 state allowlist")
    return Telegram.request(get_request(ref))


def decode_state_frame(ref: ObjectRef, frame: bytes) -> dict[str, Any]:
    """Return raw slots, without assuming effective/requested state semantics.

    A reply does not echo the reference. The caller must supply the reference
    of its sole outstanding request; matching type 303 alone cannot prove it.
    """
    state_request(ref)
    reply = Telegram.decode_reply(frame)
    if reply.apdu.data_class != DataClass.DATA_OBJECTS or reply.apdu.ack != Ack.OK:
        raise LayoutError("not an acknowledged class-10 reply")
    objects = parse_get_reply(reply.apdu, frame)
    if len(objects) != 1:
        raise LayoutError("expected exactly one state object")
    obj = objects[0]
    if not obj.ok or (obj.header.type, obj.header.version, obj.header.size) != (
        303,
        1,
        7,
    ):
        raise LayoutError("unconfirmed state status, type, version or size")
    return {
        "reference": str(ref),
        "payload_hex": obj.data.hex(),
        "byte_0": obj.data[0],
        "byte_1": obj.data[1],
        "byte_2": obj.data[2],
        "float_slot_raw": read_f32(obj.data, 3),
    }


async def capture_operation_state(recorder: Recorder, identity: Identity) -> dict[str, Any]:
    """One sequential capture on an already authenticated, exclusive connection.

    Caller owns identity freshness, polling pause, disconnect and resume. Stop
    on any failed response: same-type replies cannot safely be reassigned after
    an error. Cancellation propagates. No retries, bus initialization or SETs.
    """
    if not is_target(identity):
        raise ValueError("capture refused: target identity or firmware differs")
    outcomes = {}
    recorder.recording = True
    async with asyncio.timeout(35):
        for ref in STATE_REFS:
            if not recorder.is_connected:
                break
            recorder.label = f"alpha3_state_{ref.id}_{ref.sub}"
            try:
                reply = await recorder.request(state_request(ref), timeout=10.0)
                if reply.raw is None:
                    raise LayoutError("missing original state frame")  # noqa: TRY301 - caught below, recorded as outcome
                outcomes[str(ref)] = decode_state_frame(ref, reply.raw)
            except (GrundfosError, LayoutError) as err:
                outcomes[str(ref)] = {"error": type(err).__name__}
                break
    return outcomes
