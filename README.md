# Grundfos Bluetooth for Home Assistant

[![CI](https://github.com/83noit/ha-grundfos-ble/actions/workflows/ci.yml/badge.svg)](https://github.com/83noit/ha-grundfos-ble/actions/workflows/ci.yml)
[![HACS](https://github.com/83noit/ha-grundfos-ble/actions/workflows/hacs.yml/badge.svg)](https://github.com/83noit/ha-grundfos-ble/actions/workflows/hacs.yml)
[![Hassfest](https://github.com/83noit/ha-grundfos-ble/actions/workflows/hassfest.yml/badge.svg)](https://github.com/83noit/ha-grundfos-ble/actions/workflows/hassfest.yml)
[![Release](https://img.shields.io/github/v/release/83noit/ha-grundfos-ble?sort=semver)](https://github.com/83noit/ha-grundfos-ble/releases)
[![HACS Default](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://github.com/hacs/default)
[![License: MIT](https://img.shields.io/github/license/83noit/ha-grundfos-ble)](LICENSE)

Watch a **Grundfos ALPHA2 GO**, **ALPHA HWR** or **ALPHA3** circulator pump from Home
Assistant, over Bluetooth LE. Local, no cloud, no account. It talks to the pump directly, in the pump's own
language (GENIbus).

You get sensors for flow, head, power, speed, voltage, temperatures, control mode, setpoint,
alarms and warnings. It only reads, unless you [allow control](#control) of an ALPHA2 GO
or ALPHA3: then you can also change its mode, setpoints and AutoNight, start or stop it, and on an
ALPHA2 GO change its flow limiters.

It's built on the [grundfos-ble](https://github.com/83noit/grundfos-ble) library, which
[credits](https://github.com/83noit/grundfos-ble#acknowledgements) the projects it learned
from. Status: alpha, tested on one ALPHA2 GO XX-75, and by their owners on one ALPHA HWR (an
ALPHA 15-58F) and one ALPHA3 (a 25-40 180).

This project has nothing to do with Grundfos.

This page covers the essentials; [the docs folder](docs/README.md) has the details.

## What you need

- A Grundfos ALPHA2 GO, an ALPHA HWR (for example an ALPHA 15-58F) or an ALPHA3.
  Other Grundfos Bluetooth pumps, like the SCALA1, talk the same way but aren't supported yet. You can still
  add one from *Add integration*, for data collection: it pairs once, records what the pump
  answers and creates no sensors. Download its diagnostics and attach them to a request so
  support can be added: see [Asking for a new pump](docs/new-pump.md). Automatic discovery stays
  quiet about these pumps.
- Home Assistant 2026.11 or newer.
- **A Bluetooth proxy that can make connections, within a few metres of the pump.** An ESPHome
  device with `bluetooth_proxy:` works (it makes connections unless you turn that off). The
  connection has to come up within about three seconds of you pressing the pump's button, so
  a weak or distant proxy won't do. Shelly devices only pass on what they hear and can't
  connect, so they can't be used for this pump. **One connecting proxy that's clearly closest
  to the pump** works best: the pairing belongs to the proxy that made it, and Home Assistant
  might try a different one.
- An ESPHome on that proxy that's new enough to pair, but not 2026.10, which forgets a pairing
  after one connection. ESPHome 2026.11 fixed that. The integration opens a repair issue if it
  spots either problem.
- The pump switched on. Lots of setups switch the pump through a thermostat. That's fine: the
  sensors go unavailable while the pump is off and come back when it does. But you need it on
  to pair.

## Install

**Marketplace (Home Assistant 2026.11+):** Settings → Marketplace → search for "Grundfos
Bluetooth" → install. If it doesn't show up under *Add integration* afterwards, restart Home
Assistant.

**By hand:** copy `custom_components/grundfos_ble` into your `config/custom_components/` and
restart Home Assistant.

Home Assistant fetches the [`grundfos-ble`](https://pypi.org/project/grundfos-ble/) library
from PyPI by itself.

## Pair the pump

1. Home Assistant finds the pump on its own (Settings → Devices & services shows it under the
   name you gave it in Grundfos GO). Select *Add*. You can also add it by hand with *Add
   integration* → Grundfos Bluetooth.
2. The first screen lists the proxies that hear the pump, and which of them can connect to it.
   If none can, sort that out first.
3. Select *Submit*. A waiting screen comes up. **Now press the Bluetooth button on the pump.**
   The pump accepts pairing for about three seconds after the press. As soon as the integration
   sees the pump announce the press, it connects through the strongest proxy, pairs, reads the
   pump's identity and checks which optional values it has.
4. If the waiting screen is still there ten seconds after a press, press again: for a minute, every
   press gets a new try. If that doesn't work, the screen tells you why; submit again for another
   minute.

### The one thing to know about the bond

The pairing (the bond) is stored **on the proxy that paired**. That means:

- The pump can keep more than one bond. In testing, pairing the Grundfos GO app on a phone
  didn't disturb Home Assistant's bond, and the phone reconnected later without a button press.
- If you move, replace or re-flash the proxy, use *Reconfigure* on the integration to pair the
  new one. Home Assistant picks the proxy by signal strength and recent failures. A proxy
  without a bond gets turned away and Home Assistant moves on, so the odd failed reading is
  normal when several proxies hear the pump. Keeping one clearly closest avoids it. If it
  happens often, see [When several proxies hear the pump](docs/several-proxies.md).
- While the Grundfos GO app is connected, the pump stops advertising, so Home Assistant shows it
  as unavailable. It comes back about a minute after the app disconnects. Use *Disconnect* in
  the app rather than just closing it. While Home Assistant is connected (a few seconds per
  reading), the app has to wait. Polling pauses for ten seconds when the pump announces a button
  press, so it doesn't steal the pairing window from the app.

## Entities

| Entity | Notes |
|---|---|
| Flow, Head, Power, Speed | The main readings. Head has no device class (it's in metres of water). |
| Electronics temperature | Diagnostic. Which temperature sensor the pump reports here isn't confirmed. |
| Control mode, Setpoint | From what the pump is actually running. The setpoint's unit follows the mode: metres, rpm or m³/h. |
| Alarm code, Warning code | One of Grundfos's error codes, or `none` when all is well. Read over the connection. |
| Media temperature | The pump's own estimate of the water temperature. |
| Connected | Diagnostic: on while the pump is advertising and recent readings worked. |
| Voltage, Differential pressure, DC-link voltage, Current, DC power, Ambient temperature, PCB temperature, Running time in the last 24 h, Operating time since commissioning, Powered time since commissioning, Power-ups, Operation mode, flow limits, AutoNight, limiter flags, Starts in the last 24 h, Signal strength | Off by default; turn on the ones you want. DC power and the temperature slots are decoded from recorded traffic and marked unconfirmed. |
| Energy | Total energy, kept by the pump. |
| Start count, Current run time | Diagnostic counters. The first counts since the pump was first set up; the run time starts again at every start. |

**If a plug, relay or thermostat switches the pump's power**, the operating time, powered time and
energy can fall back when it goes off: see [Pumps whose power is switched](docs/switched-pumps.md).

## Options

*Configure* → poll interval, 15–600 s (60 s by default). Each reading opens a short connection,
and the integration only polls while the pump is advertising, so a pump switched off by its
thermostat costs nothing.

The same form has *Allow control*, for a pump that can be changed.

## Control

**This is not a safety device.** Bluetooth drops out, Home Assistant restarts and automations have
mistakes in them. If something has to keep the water moving, such as a wood stove or a solid-fuel
boiler, protect it with something that works without Home Assistant.

Control works on the **ALPHA2 GO** and the **ALPHA3**, and nothing can be changed until you allow it in
*Configure*. You choose the control modes Home Assistant may select, a minimum for each, and whether
it may change the flow limiters (ALPHA2 GO only), switch AutoNight and stop the pump.

[Controlling the pump](docs/control.md) explains how to turn it on, what the minimum does and
doesn't protect, and how to use it in automations.

## How data is updated

The pump doesn't send updates by itself, so the integration asks it. Home Assistant's Bluetooth
integration listens for the pump's advertisements to know it's switched on and in range. It
hears one about every 8 s, though a computer next to the pump can catch several a second. While
the pump is there, and once the poll interval has passed, the integration connects, encrypts,
reads the values the pump has, and disconnects.

If a reading times out or loses the connection, it's tried once more on a fresh connection,
starting from the value that failed. If an optional value (alarms, statistics, energy and so
on) didn't come through in a reading, it shows as unavailable for that reading instead of
keeping an old value. A value that keeps getting no answer is skipped for more and more
readings (1, 2, 4 … 32). A reading usually takes a few seconds; with retries it's cut off at
75 s.

Pumps heard by the same proxy take turns: Home Assistant connects to one at a time, so they don't
compete for it. Pumps with no proxy or adapter in common don't wait for each other. A pump that
hangs holds up the others for 20 s at most, and a change goes ahead of the readings that are
waiting. While you pair a pump, new readings of those that share a proxy with it wait, for a
minute and a half at most. With many pumps, or slow ones, a reading can come later than the poll
interval says.

If no advertisement arrives for about 40 s, or three readings in a row fail, the entities go
unavailable, and readings from before a power cut aren't shown again. Each time that happens
you get one line in the log at info level, and another when the pump is back.

## Use cases

- Log when a thermostat-switched pump runs, and how long each run lasts.
- Check that the flow and head match what your heating circuit should be doing.
- Hear about a blocked rotor or the pump running dry without walking over to it.

## Examples

Get a notification for any active alarm (replace `my_pump` with your pump's name):

```yaml
alias: Pump alarm
triggers:
  - trigger: state
    entity_id: sensor.my_pump_alarm_code
    not_to:
      - none
      - unavailable
      - unknown
actions:
  - action: notify.notify
    data:
      message: "Pump alarm: {{ states('sensor.my_pump_alarm_code') }}"
```

## Troubleshooting

[Troubleshooting](docs/troubleshooting.md) explains the messages and repair notices you may see, and
how to get diagnostics and a debug log. **Before you open an issue**, update to the
[latest release](https://github.com/83noit/ha-grundfos-ble/releases/latest), check that the problem
is still there, and see
[what to include](https://github.com/83noit/ha-grundfos-ble/blob/main/SUPPORT.md#reporting-a-problem).

## Known limitations

- Alpha, built in my spare time for my own setup: see
  [SUPPORT.md](https://github.com/83noit/ha-grundfos-ble/blob/main/SUPPORT.md) for what to expect.
- Control is for the ALPHA2 GO and the ALPHA3 only: see [Control](#control).
- ESPHome Bluetooth proxies are what's tested here. A local Linux (BlueZ) adapter can pair
  since 0.1.2, and an ALPHA3 owner polls through a USB one, but a built-in adapter may drop polls, which show up
  as gaps in the history. An ESPHome proxy near the pump is the way to go. When you pair
  through a local adapter, it keeps the bond it already has unless the pump turns that bond
  down during the button window, so a *Reconfigure* you give up on leaves a working bond alone.
  If the pump announces a button press all the time, the integration can't see a real one and never
  removes the bond. If pairing then keeps failing, remove the pump with `bluetoothctl` first.
- Three kinds of pump: the ALPHA2 GO, the ALPHA HWR and the ALPHA3. The ALPHA HWR
  doesn't report an electronics temperature, so that sensor stays unknown. The ALPHA3 has no
  temperature sensors (its readings that look like temperatures aren't confirmed yet), flow
  limiters or panel setting. Any other pump can only be added for
  data collection (see What you need).
- The bond lives on the proxy that paired (see above).
- The Grundfos GO app and Home Assistant can't both be connected at once.
- Some decoded values aren't confirmed yet, and they're labelled that way.

## Remove

Settings → Devices & services → Grundfos Bluetooth → ⋮ → *Delete*. It's fine to leave the bond
on the proxy. Then remove the integration in the Marketplace if you don't want the files any
more.

## Development

```sh
nix develop                      # or: uv sync && source .venv/bin/activate
ruff check . && ruff format --check .
mypy
pytest --cov
```

The tests use `pytest-homeassistant`, and replay the pump from frames recorded on a real
ALPHA2 GO (they ship with `grundfos-ble`).

To work against a local copy of the library, run `uv pip install -e ../grundfos-ble` in the
activated environment and call the tools directly: `uv sync` and `uv run` put the locked
release back.

## Licence

MIT, see [LICENSE](LICENSE).
