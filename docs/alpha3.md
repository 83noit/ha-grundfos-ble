# Experimental ALPHA3 Model B support

This is an **experimental extension in this fork**. It is not part of upstream, it is verified
on exactly one pump, and one of its options **writes to the pump**. If that is not what you
want, leave the options off: without them the integration behaves like upstream.

Nothing here comes from Grundfos. Use it at your own risk.

## What is verified, and on what

| | |
|---|---|
| Pump | ALPHA3 25-60 180, Model B |
| Product number | 99371929 |
| Model string | `6m GSC ALPHA3 B`, unit family 52, type 1 |
| Application software | 99365052V01.00.06.00429 |
| Bluetooth software | 99365068V03.00.06.00001 |
| Home Assistant | 2026.12.0 on Home Assistant OS, local Bluetooth adapter (Intel, USB) |

The integration reads these identity strings before every session and **refuses to continue
if any of them differs**. Other ALPHA3 variants or firmware may well work the same way, but
nobody has checked, so nothing is assumed. If you have a different one, use the data
collection flow (see [new-pump.md](new-pump.md)) and open an issue.

## Setup

1. Add the pump through *Add integration* → Grundfos Bluetooth as a **data collection**
   entry and pair it with the pump's Bluetooth button, as described in the README. This
   stores the bond on the Bluetooth adapter that paired. The extension only works through
   that same adapter, with no fallback to another one.
2. Open the entry's options. For a matching pump three extra switches appear:
   - `alpha3_live` (experimental ALPHA3 sensors, fixed 60 s interval),
   - `alpha3_controls` (the control mode selector, **writes to the pump**),
   - `alpha3_probe` (the read-only diagnostic button).
   `alpha3_controls` and `alpha3_probe` need `alpha3_live`.
3. Disconnect Grundfos GO Remote. While Home Assistant or the app holds the connection, the
   other cannot connect; the sensors go unavailable if the app has it.

## Entities

| Entity | Needs | What it does |
|---|---|---|
| Flow, head | `alpha3_live` | Estimates reported by the pump (object 93/289). Not compared with the display. |
| Power, speed, voltage, current | `alpha3_live` | Motor values (object 87/69). Not compared with the display. |
| Last measurement | `alpha3_live` | Time of the last complete reading. |
| Energy, operating time, number of starts | `alpha3_live` | Lifetime counters (objects 87/1, 93/1). Compared by the owner with GO Remote: they matched. |
| Control mode code, operation mode code, control source code | `alpha3_live` | Raw codes of objects 86/6, 86/8, 86/10. Source code 1 has been observed; its meaning is not documented here. |
| Control mode (select) | `alpha3_controls` | `radiator_autoadapt` (13), `underfloor_autoadapt` (14), `combined_autoadapt` (15), `constant_pressure` (0), `proportional_pressure` (1) and `constant_curve` (2, the app's "Konstantkennlinie"); modes 0, 1 and 2 were each verified once on 2026-12-04, see below. Changes are only offered between 0 or 14 and each of 1 and 2. |
| Constant pressure setpoint (number, m) | `alpha3_controls` | The stored setpoint of object 86/16, limited to the limits this pump reports (86/15). Writing it in mode 14 changes nothing visible; it applies after a switch to constant pressure. |
| Effective setpoint slot 86/8 (sensor, Pa) | `alpha3_live` | Diagnostic. The setpoint slot of the state object, not the estimated head. |
| Active alarms, active warnings (sensors) | `alpha3_live` | Counts from objects 88/0 and 88/11; the raw codes are an attribute. The pump has only ever answered "no code"; codes are not translated into text because the ALPHA3 code table is unverified. |
| Starts in the last hour/24 h, running time of the last 24 h, duration of the last run, power-ups, power-on time (sensors, disabled by default) | `alpha3_live` | Further fields of object 93/1 (ALPHA2 GO layout), plausible against this pump's answer but not shown in GO Remote, so not compared. |
| Automatic night setback (sensor, off/on) | `alpha3_live` | Read-only status of object 90/8 (type 333, one byte). `off` matched the switch in GO Remote on 2026-12-04. |
| Automatic night setback (switch) | `alpha3_controls` | Writes the same byte after reading the state objects and the current value; read back over a second connection; locks on any unclear result; logged like every change. Verified once on 2026-12-05 (off, on, off). |
| Last control operation (sensor) | `alpha3_controls` | Time and summary of the last change; the persistent log keeps the state before and after each change. |
| Check pump state and acknowledge control lock (button) | `alpha3_controls` | Reads the pump and clears a control lock if the state is normal. Available only while locked. Never writes. |
| Read candidate objects (button) | `alpha3_probe` | One read-only session per press; raw replies appear in the diagnostics. |

## Changes made outside Home Assistant

With `alpha3_controls` every poll is compared with the previous one. If the control mode, the
operation mode, the control source or the constant pressure setpoint changed without an operation of
this integration (for example in Grundfos GO Remote), a log entry `external` records the old and new
values and the time window, and the event `grundfos_ble_external_change` is fired. A change while Home
Assistant was not running is found at the next start, with a long window. The first poll after a
verified or failed operation only sets a new baseline. This is observation only, nothing is written.

## How writing is kept small

Changing the control mode is the only write. Per selection:

1. A lock is saved to storage **before** anything is sent, so a restart or crash cannot
   re-arm writes by accident.
2. One session: identity and firmware check, read objects 86/6, 86/8 and 86/10, check that
   they show a normal state.
3. **One** SET of object 86/10 that changes only the mode byte and keeps the other bytes.
4. The acknowledgement and all three objects are checked, the link is closed, and a fresh
   connection reads them again. Only then is the lock cleared.

What it does not do: retry, repeat after a timeout or a restart, write object 86/6 or 86/19,
send remote or local commands, take over the bus, change setpoints or the operating mode
(normal/stop/min/max), or accept raw telegrams. A failed or unclear change leaves the control
locked until you have looked at the pump and used the acknowledgement button, which only
reads.

Offered changes: 14 ↔ 15 and 14 ↔ 13. A direct change between 13 and 15 is refused. Selecting
the mode that is already active only triggers a refresh.

Hardware tests (owner's pump, over the normal select entity):

| Date | Change | Result |
|---|---|---|
| 2026-12-03 | 14 → 15 → 14, supervised, before the select entity existed | acknowledged, confirmed over a second connection |
| 2026-12-04 | 14 → 15 → 14 through the select entity | acknowledged, confirmed over a second connection |
| 2026-12-04 | 14 → 13 → 14 through the select entity | acknowledged, confirmed over a second connection |
| 2026-12-04 | 14 → constant pressure (0) at a stored setpoint of 2.0 m through the select entity | acknowledged, confirmed over a second connection; effective setpoint slot 19 607.84 Pa, estimated head 1.96 m, power 19.9 → 11.9 W |
| 2026-12-04 | constant pressure → proportional pressure (1) → constant pressure through the select entity | acknowledged and confirmed both ways, about 55 s in mode 1 |
| 2026-12-04 | constant pressure → constant curve (2), first attempt | the pump took the mode, but the check directly after the SET came too early and locked the control; return via mode 14 because the step-up guard compared pascal with rpm |
| 2026-12-04 | constant pressure → constant curve (2) → constant pressure, second attempt with both fixes (re-reading up to three times, rpm-aware guard) | acknowledged and confirmed both ways, about 55 s in mode 2 |
| 2026-12-05 | automatic night setback off → on → off through the switch | acknowledged and confirmed over a second connection both ways; the setting was on for about 16 minutes because a tool call failed once |
| 2026-12-04 | constant pressure setpoint 4.5 m → 2.9 m in mode 14 through the number entity | acknowledged, confirmed over a second connection; only the four setpoint bytes of 86/16 changed, mode and limits unchanged |

In the constant curve the setpoint slot of object 86/8 is a speed in rpm (3800 observed), not a pressure; the "effective setpoint" sensor therefore shows nothing in that mode. Not tested: how the pump behaves in constant pressure over days, the return to AUTOADAPT from mode 0 over several days, how the pump behaves over days in mode 13, any other mode, any other firmware, and
what happens when GO Remote changes the mode while Home Assistant is connected.

## What the probe found

The read-only probe asked for 20 candidate objects on 2026-12-04. Fourteen were answered; six
(86/350, 93/300, 86/600, 86/601, 86/620 and 86/621) came back with object status 4. The raw
replies are in
[tests/alpha3/fixtures/probe-2026-12-04.json](../tests/alpha3/fixtures/probe-2026-12-04.json).
Read with the ALPHA2 GO layouts as an assumption, the pump reports factory limits of 1.5–4.5 m
for constant pressure and underfloor AUTOADAPT and 2.0–4.5 m for proportional pressure and
radiator AUTOADAPT, and its numbers fit 9804 Pa per metre. The integration does not expose
these as entities yet, and none of it has been compared with GO Remote.

## Protocol sources

Object layouts come from the ALPHA2 GO profile of
[grundfos-ble](https://github.com/83noit/grundfos-ble), the ESPHome
[alpha3 component](https://esphome.io/components/sensor/alpha3/), the ALPHA3 binding in
openHAB and [Seba65439/esphome-grundfos-alpha3](https://github.com/Seba65439/esphome-grundfos-alpha3)
(MIT). They were used as sources of facts (object references, types, sizes) and checked against
this pump's answers; the Python in this fork was written separately and no code from those
projects was copied. The mode-change sequence deliberately differs from the ESPHome project,
which also rewrites object 86/6, because that is not needed on this pump.

## Reporting problems

Diagnostics shorten Bluetooth addresses to their last two bytes and redact the serial number
and the pump's name. They still include model, product and firmware information and, for the
probe, raw replies and counters. Look through them before attaching them to a public issue.
