# Controlling the pump

**This is not a safety device.** Bluetooth drops out, Home Assistant restarts and automations have
mistakes in them. If something has to keep the water moving, such as a wood stove or a solid-fuel
boiler, protect it with something that works without Home Assistant.

Control works on the **ALPHA2 GO** and the **ALPHA3**, which has no flow limiters and no constant flow. The ALPHA HWR stays
read-only until an owner has run the library's
[write test](https://github.com/83noit/grundfos-ble#testing-writes-on-your-pump) on one.

## Turn it on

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

## What the minimum does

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

## Stopping the pump

**A stopped pump stays stopped, even after a power cut.** Don't allow it if a thermostat or relay
powers the pump when something needs circulation: the pump would have power and not turn. While the
pump is stopped, a repair notice says so, through restarts and power cuts, until a reading shows it
running. Start it with the *Start* button (there whenever control is allowed), its panel or the
Grundfos GO app.

## The controls

| Entity | Notes |
|---|---|
| Control mode (select) | Only the modes you chose; unknown while the pump runs another one. |
| Constant pressure, proportional pressure, constant curve and constant flow setpoint (numbers) | In metres, rpm or m³/h. Each is available only while the pump runs that mode. |
| Start, Stop (buttons) | Start while the pump is stopped or its motor stands still, Stop while it runs. |
| AutoNight, Maximum and Minimum flow limiter (switches), Maximum and Minimum flow limit (numbers) | |
| Flow limiter active | On while either flow limiter is on. |

They show what the pump reports, never what you asked for. A change waits for a running reading to
finish (up to 20 s if it's that of another pump nearby), is sent once, and the pump is read again
straight away; that usually takes several seconds. If the connection fails before anything was
sent, it's tried once more; after that, never. If it doesn't work, you get an error that says
whether anything changed. If the result isn't known, nothing more is sent until the pump has been
read again.

## In automations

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
