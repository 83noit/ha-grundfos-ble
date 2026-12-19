"""Read-only probe of candidate ALPHA3 objects (modes, setpoint limits, extras).

OFFLINE PREPARATION, not installed. The references below are *hypotheses* taken
from the ALPHA2 GO registry of grundfos-ble 0.6.0 (itself sourced from captured
GO traffic) and from public ALPHA3 projects. None of them is confirmed for
product 99371929; the probe exists to find out. Replies are stored raw: no
field is decoded, no unit or scaling is assumed, and nothing is turned into a
sensor or a writable value.

Safety properties (all covered by tests):

* only GET requests, only references from the PROBES allowlist;
* strictly sequential on one connection, replies carry no request id, so the
  first reply that is not clearly an answer to the outstanding request ends
  the run (the library additionally closes the link on a timeout);
* no retries, no pairing, no SET, no remote/local command, no class 3/5/7 data;
* the caller owns identity check, exclusivity (polling paused) and disconnect.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from grundfos_ble import BleTransport, GrundfosError, ProtocolError
from grundfos_ble.genibus.apdu import Ack, DataClass
from grundfos_ble.genibus.objects import ObjectRef, get_request, parse_get_reply
from grundfos_ble.genibus.telegram import SD_ERROR, Telegram


@dataclass(frozen=True)
class ProbeSpec:
    """One candidate object. ``hypothesis`` is unverified for this pump."""

    key: str
    ref: ObjectRef
    group: str
    hypothesis: str


def _p(key: str, sub_id: int, sub: int, group: str, hypothesis: str) -> ProbeSpec:
    return ProbeSpec(key, ObjectRef(sub_id, sub), group, hypothesis)


PROBES = (
    # Per-mode factory limits (ALPHA2 type 301: default/min/max as float slots).
    _p("limits_constant_curve", 86, 13, "limits", "constant speed limits (rpm?)"),
    _p("limits_constant_pressure", 86, 15, "limits", "constant pressure limits (Pa?)"),
    _p("limits_proportional_pressure", 86, 17, "limits", "proportional pressure"),
    _p("limits_autoadapt_radiator", 86, 19, "limits", "mode 13 radiator AUTOADAPT"),
    _p("limits_autoadapt_underfloor", 86, 21, "limits", "mode 14 underfloor AUTOADAPT"),
    # Per-mode user setpoints (ALPHA2 type 302; 86/16 also named by ESPHome alpha3).
    _p("setpoint_constant_curve", 86, 14, "setpoints", "constant speed setpoint"),
    _p("setpoint_constant_pressure", 86, 16, "setpoints", "constant pressure setpoint"),
    _p("setpoint_proportional_pressure", 86, 18, "setpoints", "proportional setpoint"),
    # Comfort functions.
    _p("autonight", 90, 8, "comfort", "night setback on/off (type 333?)"),
    _p("pp_curve", 90, 4, "comfort", "proportional pressure curve shape"),
    _p("panel_setting", 86, 350, "comfort", "setting chosen on the pump panel"),
    # Faults. Layouts are uint16 arrays on other family-52 pumps.
    _p("alarms", 88, 0, "faults", "active alarm codes"),
    _p("warnings", 88, 11, "faults", "active warning codes"),
    # Counters. Statistics is version 2 on ALPHA2 GO; ALPHA3 may differ.
    _p("energy", 87, 1, "counters", "lifetime energy, float64 joules (ESPHome alpha3)"),
    _p("statistics", 93, 1, "counters", "starts, operating time, power-ups"),
    _p("temperatures", 93, 300, "counters", "media / PCB / ambient temperature"),
    # Flow limiter (may belong to GO Balance, which is out of scope; read only).
    _p("flow_limit_max", 86, 600, "flow", "maximum flow limiter"),
    _p("flow_limit_min", 86, 601, "flow", "minimum flow limiter"),
    _p("flow_limit_max_range", 86, 620, "flow", "range of the maximum limiter"),
    _p("flow_limit_min_range", 86, 621, "flow", "range of the minimum limiter"),
)
GROUPS = tuple(dict.fromkeys(spec.group for spec in PROBES))
_BY_KEY = {spec.key: spec for spec in PROBES}
assert len(_BY_KEY) == len(PROBES)
assert len({spec.ref for spec in PROBES}) == len(PROBES)


def select(
    keys: Sequence[str] | None = None, groups: Sequence[str] | None = None
) -> tuple[ProbeSpec, ...]:
    """Choose a subset of the allowlist; unknown names are an error, not ignored."""
    unknown = [k for k in (keys or ()) if k not in _BY_KEY]
    unknown += [g for g in (groups or ()) if g not in GROUPS]
    if unknown:
        raise ValueError("not in the probe allowlist: " + ", ".join(unknown))
    if keys is None and groups is None:
        return PROBES
    return tuple(s for s in PROBES if s.key in (keys or ()) or s.group in (groups or ()))


def probe_request(spec: ProbeSpec) -> Telegram:
    """Build a GET for an allowlisted object only."""
    if _BY_KEY.get(spec.key) is not spec:
        raise ValueError("request is not in the ALPHA3 probe allowlist")
    return Telegram.request(get_request(spec.ref))


def describe_reply(telegram: Telegram) -> dict[str, Any]:
    """Describe one reply without interpreting its data."""
    apdu = telegram.apdu
    if apdu.data_class != DataClass.DATA_OBJECTS:
        raise ProtocolError("not a class-10 reply", telegram.raw)
    if apdu.ack != Ack.OK:
        return {"outcome": "nack", "ack": int(apdu.ack), "data_hex": apdu.data.hex()}
    objects = parse_get_reply(apdu, telegram.raw)
    if len(objects) != 1:
        raise ProtocolError("expected exactly one object", telegram.raw)
    obj = objects[0]
    header = obj.header
    if not obj.ok:
        return {
            "outcome": "object_status",
            "status": header.status,
            "data_hex": obj.data.hex(),
        }
    return {
        "outcome": "ok",
        "type": header.type,
        "version": header.version,
        "size": header.size,
        "data_hex": obj.data.hex(),
    }


def _is_error_reply(err: ProtocolError) -> bool:
    """Detect an SD_ERROR frame: the transport raises for it, yet it does answer the request."""
    try:
        return err.raw is not None and Telegram.decode(err.raw).sd == SD_ERROR
    except ProtocolError:
        return False


async def probe_objects(
    transport: BleTransport,
    specs: Sequence[ProbeSpec] = PROBES,
    *,
    per_request_timeout: float = 10.0,
) -> dict[str, dict[str, Any]]:
    """Run the GETs one after another and return one entry per attempted spec.

    A reply that is a well-formed answer, including an object status, a NACK or
    an error frame, is recorded and the run continues. Anything else (timeout,
    lost link, CRC or framing error, unexpected structure) is recorded as
    ``stopped`` and ends the run: no later request is sent, nothing is retried.
    Cancellation propagates. Entries after a stop are simply absent.
    """
    results: dict[str, dict[str, Any]] = {}
    async with asyncio.timeout(30 + 12 * len(specs)):
        for spec in specs:
            if not transport.is_connected:
                break
            request = probe_request(spec)
            try:
                reply = await transport.request(request, timeout=per_request_timeout)
                results[spec.key] = {"ref": str(spec.ref)} | describe_reply(reply)
            except ProtocolError as err:
                raw = err.raw
                if raw is not None and _is_error_reply(err):
                    results[spec.key] = {
                        "ref": str(spec.ref),
                        "outcome": "error_reply",
                        "frame_hex": raw.hex(),
                    }
                    continue
                results[spec.key] = {
                    "ref": str(spec.ref),
                    "outcome": "stopped",
                    "error_type": type(err).__name__,
                }
                break
            except GrundfosError as err:
                results[spec.key] = {
                    "ref": str(spec.ref),
                    "outcome": "stopped",
                    "error_type": type(err).__name__,
                }
                break
    return results
