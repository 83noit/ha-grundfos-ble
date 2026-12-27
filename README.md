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
alarms and warnings. It only reads, unless you [allow control](#control) of an ALPHA2 GO (in
beta): then you can also change its mode, setpoints, flow limiters and AutoNight, and start or
stop it.

It's built on the [grundfos-ble](https://github.com/83noit/grundfos-ble) library, which
[credits](https://github.com/83noit/grundfos-ble#acknowledgements) the projects it learned
from. Status: alpha, tested on one ALPHA2 GO XX-75, and by their owners on one ALPHA HWR (an
ALPHA 15-58F) and one ALPHA3 (a 25-40 180).

This project has nothing to do with Grundfos.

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
  Nobody knows how many bonds it can keep.
- If you move, replace or re-flash the proxy, use *Reconfigure* on the integration to pair the
  new one. Home Assistant picks the proxy by signal strength and recent failures. A proxy
  without a bond gets turned away and Home Assistant moves on, so the odd failed reading is
  normal when several proxies hear the pump. Keeping one clearly closest avoids it. If it
  happens often, see [below](#when-several-proxies-hear-the-pump).
- While the Grundfos GO app is connected, the pump stops advertising, so Home Assistant shows it
  as unavailable. It comes back about a minute after the app disconnects. Use *Disconnect* in
  the app rather than just closing it. While Home Assistant is connected (a few seconds per
  reading), the app has to wait. Polling pauses for ten seconds when the pump announces a button
  press, so it doesn't steal the pairing window from the app.

### When several proxies hear the pump

**The problem.** Home Assistant chooses the proxy for each connection by signal strength, recent
failures and free connections. It doesn't take pairings into account, so it can choose a proxy
the pump isn't paired with. The pump refuses that one, and the reading fails.

**Why there's no setting for it.** Integrations have no supported way to choose the proxy: that
happens in Home Assistant's Bluetooth library, habluetooth. Choosing one for a paired device
[has been requested](https://github.com/Bluetooth-Devices/habluetooth/issues/628). As of December
2026 the request is still open, but a maintainer has replied that the suggested solutions "would
defeat the whole purpose of this library". Some integrations override the library's internals
instead. This one doesn't, because any Home Assistant update could break that.

**What you can do.** An occasional failed reading is harmless. If they're frequent, first try moving
the paired proxy closer to the pump. If that isn't enough, make the other proxies ignore the pump.
Home Assistant then doesn't know they can reach it, and they keep working for your other devices.
The community component
[esphome-ble-advert-filter](https://github.com/davidcoulson/esphome-ble-advert-filter) does this.
Add it to each ESPHome proxy that should ignore the pump, **not to the one it's paired with**:

```yaml
external_components:
  - source:
      type: git
      url: https://github.com/davidcoulson/esphome-ble-advert-filter
      ref: v2.7.0
    components: [ble_advert_filter]

ble_advert_filter:
  mac_blocklist:
    - "AA:BB:CC:DD:EE:FF"  # the pump's Bluetooth address, shown on its device page
```

- The component isn't part of this project, and it hasn't been tested with these pumps.
- It needs ESPHome 2026.10 or newer. Use 2026.11 or newer: 2026.10 can make a proxy forget its
  pairings, including those with your other devices.
- The pump becomes unavailable whenever the paired proxy is offline, as no other can step in.
- To pair the pump through a proxy that ignores it, take the address off that proxy's list first.

## Entities

| Entity | Notes |
|---|---|
| Flow, Head, Power, Speed | The main readings. Head has no device class (it's in metres of water). |
| Electronics temperature | Diagnostic. Which temperature sensor the pump reports here isn't confirmed. |
| Control mode, Setpoint | From what the pump is actually running. The setpoint's unit follows the mode: metres, rpm or m³/h. |
| Alarm code, Warning code | One of Grundfos's error codes, or `none` when all is well. Read over the connection. |
| Media temperature | The pump's own estimate of the water temperature. |
| Connected | Diagnostic: on while the pump is advertising and recent readings worked. |
| Voltage, Differential pressure, DC-link voltage, Current, DC power, Ambient temperature, PCB temperature, Running time in the last 24 h, Powered time since commissioning, Power-ups, Operation mode, flow limits, AutoNight, limiter flags, Starts in the last 24 h, Signal strength | Off by default; turn on the ones you want. DC power and the temperature slots are decoded from recorded traffic and marked unconfirmed. |
| Energy | Total energy, kept by the pump; it survives a power cut. |
| Start count, Operating time since commissioning, Current run time | Diagnostic counters. The first two count since the pump was first set up; the run time starts again at every power-up. |

## Options

*Configure* → poll interval, 15–600 s (60 s by default). Each reading opens a short connection,
and the integration only polls while the pump is advertising, so a pump switched off by its
thermostat costs nothing.

The same form has *Allow control*, for a pump that can be changed.

## Control

**This is not a safety device.** Bluetooth drops out, Home Assistant restarts and automations have
mistakes in them. If something has to keep the water moving, such as a wood stove or a solid-fuel
boiler, protect it with something that works without Home Assistant.

Control is in beta and works on the **ALPHA2 GO** only. It was tried from Home Assistant on one, an
XX-75: constant curve and constant pressure with their setpoints, AutoNight and the maximum flow
limiter. The library's own test covered the rest on that pump; from Home Assistant, the other modes,
the minimum flow limiter, Start and Stop have only been run against a simulated pump so far.
The ALPHA HWR and the ALPHA3 stay read-only until an owner has run the library's
[write test](https://github.com/83noit/grundfos-ble#testing-writes-on-your-pump) on one.

### Turn it on

Nothing can be changed until you allow it. With the pump powered and in range, and the Grundfos GO
app disconnected:

1. Open *Configure* on the pump and turn on **Allow control**. Home Assistant reads the pump's own
   limits; it changes nothing.
2. Choose the **control modes** Home Assistant may select, and whether it may change the **flow
   limiters**, switch **AutoNight** and **stop the pump**. All are off until you turn them on.
3. Give a **minimum** for each mode that has a setpoint. There's no default: pick a value that moves
   enough water for whatever depends on the pump.

To change these later, the pump has to be in range again. Turning *Allow control* off works any
time; it removes the controls and forgets your choices.

### What the minimum does

Home Assistant never sets a lower setpoint, and won't select a mode if the setpoint the pump has
stored for it is lower. That matters because choosing a setting on the pump's panel overwrites the
stored setpoint of that mode.

It doesn't limit the panel or the Grundfos GO app, and it isn't a minimum flow. These can still
give you less water than you expect:

- **Start** runs the pump at the setpoint it has stored, which may have been lowered at the panel.
  If it's below your minimum, a repair notice says so.
- The **AUTOADAPT** modes choose their own setpoint, so they can't have a minimum.
- The **maximum flow limiter** holds the pump back without changing the setpoint it reports.
  *Flow limiter active* tells you when one is on.
- **AutoNight** makes the pump run slower at night.

### Stopping the pump

**A stopped pump stays stopped, even after a power cut.** Don't allow it if a thermostat or relay
powers the pump when something needs circulation: the pump would have power and not turn. While the
pump is stopped, a repair notice says so, through restarts and power cuts, until a reading shows it
running. Start it with the *Start* button (there whenever control is allowed), its panel or the
Grundfos GO app.

### The controls

| Entity | Notes |
|---|---|
| Control mode (select) | Only the modes you chose; unknown while the pump runs another one. |
| Constant pressure, proportional pressure, constant curve and constant flow setpoint (numbers) | In metres, rpm or m³/h. Each is available only while the pump runs that mode. |
| Start, Stop (buttons) | Start while the pump is stopped, Stop while it runs. |
| AutoNight, Maximum and Minimum flow limiter (switches), Maximum and Minimum flow limit (numbers) | |
| Flow limiter active | On while either flow limiter is on. |

They show what the pump reports, never what you asked for. A change waits for a running reading to
finish (up to 20 s if it's that of another pump nearby), is sent once, and the pump is read again
straight away; that usually takes several seconds. If the connection fails before anything was
sent, it's tried once more; after that, never. If it doesn't work, you get an error that says
whether anything changed. If the result isn't known, nothing more is sent until the pump has been
read again.

### In automations

Use the **`grundfos_ble.set_operation`** action. Home Assistant silently skips an entity that's
unavailable, so with the select and the numbers an automation carries on as if the change had
worked. `set_operation` fails instead. It can also set a mode and its setpoint together, even when
the stored setpoint is below your minimum.

```yaml
actions:
  - action: grundfos_ble.set_operation
    data:
      config_entry_id: YOUR_PUMP  # choose the pump in the visual editor to fill this in
      mode: constant_curve
      setpoint: 3000
    response_variable: result
```

| Field | |
|---|---|
| `config_entry_id` | The pump. |
| `mode` | One of the modes you chose, such as `constant_curve` or `cp_autoadapt`. |
| `setpoint` | Metres for the pressure modes, rpm for constant curve, m³/h for constant flow. Without it, the pump uses the setpoint it has stored. |

The response holds `outcome` (`applied`, `unchanged`, or `adjusted` if the pump took another value)
and the `mode`, `setpoint` and `unit` the pump now runs.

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

- **"No Bluetooth proxy that can make connections hears this pump."** Only listen-only
  scanners (Shelly, or a proxy with `active: false`) can see the pump. Add an ESPHome proxy, or
  move one closer.
- **"The pump refused pairing … took N s"** The connection arrived after the three-second
  window: the proxy is too far away or too slow. Move it closer, then try again.
- **"Pair … again" under Settings → Devices & services.** The pump turned down the
  encrypted connection at least three times over ten minutes or more, and accepted none in between.
  That's expected if the proxy holding the bond was replaced or wiped.
  Until you pair again, the integration polls every 10 minutes, and the request closes itself
  as soon as the pump answers one. Only refusals through the proxy that holds the bond count. Nobody has seen
  the pump lose a bond by itself, and re-pairing hasn't been tried on real hardware yet, so
  please open an issue if you see this.
- **Repair "… forgets the pairing".** After a good reading, the pump started turning the proxy
  away within half an hour of pairing, and kept doing so for ten minutes. Proxies on ESPHome
  2026.10 (ESP-IDF 5.5.6) forget a pairing after one connection. Update the proxy to ESPHome
  2026.11 or newer, then *Reconfigure*. Firmware built on Windows or with PlatformIO doesn't get
  that fix: build it another way, or stay on ESPHome 2026.9. The diagnostics list each proxy's
  model and ESPHome version.
- **Repair "… cannot pair".** The proxy's ESPHome can't pair; update it.
- **Repair "… has not answered for an hour".** The pump is advertising but every reading fails.
  Close the Grundfos GO app, restart the proxy, or *Reconfigure*.
- **Repair "… sends data this version can't read".** The pump answered some of its values in a
  data version this integration doesn't know, usually after a pump software update. Those
  sensors show unknown; the others keep working. Re-pairing won't help: update the integration,
  or open an issue with the diagnostics, which keep the pump's reply.
- **Repair "… is stopped".** The pump is stopped and moves no water; see
  [Stopping the pump](#stopping-the-pump).
- **Repair "… may be running below your minimum".** A change went wrong halfway, or the pump was
  started with a low setpoint. Check the pump. The
  notice closes once a reading shows it at or above your minimum.
- **"Couldn't read the pump" when you allow control.** The pump has to be powered, in range and not
  connected to the Grundfos GO app at that moment.
- **Pairing says "the pump paired but did not answer".** Some ALPHA3 pumps encrypt and then
  never answer until they're reset to factory settings (esphome/issues#4736). Nobody has seen
  an ALPHA2 GO do it. Switch the pump off and on, then try again.
- **The values look odd.** Download the diagnostics (device page → ⋮ → Download diagnostics).
  They include the raw frames, the proxies that hear the pump with their signal strength, and
  which optional values the pump answered. Attach them to an issue.
- Turn on debug logging (integration page → ⋮ → Enable debug logging) to see each reading's
  proxy, timings and connection events. It covers `custom_components.grundfos_ble`,
  `grundfos_ble` and `ble_bond`. To see every frame sent and received, also set
  `ble_bond.frames` to debug (Developer tools → Actions → `logger.set_level`). This integration
  shortens Bluetooth addresses in its log lines to their last two bytes, and shows proxies by
  their shortened address, not their name. Home Assistant's own Bluetooth log lines
  (`habluetooth`, `bleak`) still show full addresses and proxy names, so check a log before you
  paste it into an issue.
- Before you open an issue, see [what to include](https://github.com/83noit/ha-grundfos-ble/blob/main/SUPPORT.md#reporting-a-problem).

## Known limitations

- Alpha, built in my spare time for my own setup: see
  [SUPPORT.md](https://github.com/83noit/ha-grundfos-ble/blob/main/SUPPORT.md) for what to expect.
- Control is in beta, and for the ALPHA2 GO only: see [Control](#control).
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
