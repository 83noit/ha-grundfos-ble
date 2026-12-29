# Pumps whose power is switched

If a smart plug, relay or thermostat switches your pump's power, some of its counters can fall back
each time the power goes off. The pump keeps these counters itself and saves them only now and then.
When it's switched on again, it carries on from the last value it saved.

The integration shows what the pump reports, so its values match the pump's own. This page explains
what to expect, and how to get better totals for the energy and the operating time.

## What falls back

These are the rules an ALPHA2 GO follows, worked out from its history over 25 power cuts:

| Counter | When the pump saves it | What a power cut loses |
|---|---|---|
| Operating time | When the motor starts, then after every 5 minutes it runs without stopping | The time since the last save |
| Energy | After every 5 minutes with power, whether or not the motor runs | The energy since the last save, 1 to 2 Wh at most at 20 W |
| Start count | When the motor starts | Nothing |
| Current run time | Never: it starts again at every start | Nothing you'd miss |

The running time and starts in the last 24 hours start again after a power cut too.

**Short runs are the problem.** If the motor always runs for less than 5 minutes before the power
goes off, the operating time never gets as far as a save. It climbs during each run, then returns to
the same value. A pump that stays powered saves its operating time at the next start, so it doesn't
have this problem.

If you have the operating time turned on and three runs in a row aren't counted, a repair notice
says so. It closes by itself once a run is counted.

## What you can do

- **Leave the pump powered** if you can, and let its own modes or schedule start and stop it.
- **If you switch its power, keep it on for a little over 5 minutes** rather than a little under.
  That gives the pump time to save its energy. It only helps the operating time if the motor runs all
  that while.
- **Use *Current run time*** to see how long a run lasts. It's right however short the run is.

**Never change the timing of a heating or safety circuit for the sake of a counter.** A pump that
stops while a stove or boiler is still hot can let the water overheat.

## An energy total that doesn't fall back

Home Assistant's *Utility Meter* helper can add up the increases and ignore the falls:

1. Go to Settings → Devices & services → *Helpers* → *Create helper* → **Utility Meter**.
2. Give it a name, and choose the pump's *Energy* as the **input sensor**.
3. Leave the **meter reset cycle** at *No cycle*.
4. Turn **Periodically resetting** off, and leave **Net consumption** off. With *Periodically
   resetting* on, it skips the first reading after each time the pump was off.

It counts from zero when you create it. To carry on from the pump's figure, set it once with the
`utility_meter.calibrate` action. Then use the helper instead of the pump's *Energy* in the Energy
dashboard, not as well as it.

It can't count what the pump used after the last reading before a power cut, unless the pump had
saved it. If your smart plug measures energy itself, its own total misses nothing.

## An operating time that doesn't fall back

Which way is best depends on how long the motor usually runs without stopping:

- **More than 5 minutes: a helper, no YAML.** Create a *Utility Meter* as for the energy above, with
  *Operating time since commissioning* as the input sensor. Turn that sensor on first, on the pump's
  device page. The helper only misses time that Home Assistant didn't read and the pump didn't save.
- **Less than 5 minutes: a template sensor.** The helper would miss much of each run, because it
  can't use *Current run time*. This needs YAML: the *Template* helper in the UI can't remember the
  last reading.

The template sensor follows the pump's operating time, and when a new run begins after a fall, it adds
the *Current run time* instead. To set it up:

1. Turn on *Operating time since commissioning* on the pump's device page. Leave it and *Current run
   time* in hours: with any other unit, the estimate waits.
2. Add this to your `configuration.yaml`, with your pump's name in place of `my_pump`:

```yaml
template:
  - triggers:
      - trigger: state
        entity_id: sensor.my_pump_operating_time_since_commissioning
        for: "00:00:02"
    variables:
      total: "{{ states('sensor.my_pump_operating_time_since_commissioning') | float(none) }}"
      run: "{{ states('sensor.my_pump_current_run_time') | float(none) }}"
      starts: "{{ states('sensor.my_pump_start_count') | int(none) }}"
    conditions:
      - condition: template
        value_template: >
          {{ none not in [total, run, starts]
             and is_state_attr('sensor.my_pump_operating_time_since_commissioning', 'unit_of_measurement', 'h')
             and is_state_attr('sensor.my_pump_current_run_time', 'unit_of_measurement', 'h') }}
    sensor:
      - name: My pump operating time estimated
        unique_id: my_pump_operating_time_estimated
        device_class: duration
        unit_of_measurement: h
        state_class: total
        state: >
          {% set last = this.attributes.get('last_total') %}
          {% set new_run = starts != this.attributes.get('last_starts') %}
          {% set added = [total - last, run if new_run else 0] | max if last is not none else 0 %}
          {{ (this.state | float(total) + added) | round(6) }}
        attributes:
          last_total: "{{ total }}"
          last_starts: "{{ starts }}"
```

3. Check the configuration and restart Home Assistant (Developer tools → YAML).

The estimate starts from the pump's own operating time. It misses whatever ran after the last reading
before a power cut, and any run Home Assistant didn't read, unless the pump had saved it. A shorter
poll interval helps. If you replace the pump, remove this sensor and create it again with a new
`unique_id`.
