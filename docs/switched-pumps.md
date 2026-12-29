# Pumps whose power is switched

If a smart plug, relay or thermostat switches your pump's power, some of its counters can fall back
each time the power goes off. The pump keeps these counters itself and saves them only now and then.
When it's switched on again, it carries on from the last value it saved.

The integration shows what the pump reports, so its values match the pump's own. This page explains
what to expect, and how to get a better energy total.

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
