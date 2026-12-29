# Troubleshooting

**Update first.** Many problems are already fixed in the
[latest release](https://github.com/83noit/ha-grundfos-ble/releases/latest); the
[changelog](../CHANGELOG.md) says what changed. Update from Settings when Home Assistant offers it,
restart, and see if the problem is still there.

- **"No Bluetooth proxy that can make connections hears this pump."** Only listen-only
  scanners (Shelly, or a proxy with `active: false`) can see the pump. Add an ESPHome proxy, or
  move one closer.
- **"The pump refused pairing … took N s"** The connection arrived after the three-second
  window: the proxy is too far away or too slow. Move it closer, then try again.
- **"Pair … again" under Settings → Devices & services.** The pump turned down the
  encrypted connection at least three times over ten minutes or more, and accepted none in between.
  That's expected if the proxy holding the bond was replaced or wiped.
  Until you pair again, the integration polls every 10 minutes, and the request closes itself
  as soon as the pump answers one. Only refusals through the proxy that holds the bond count.
  If you see this without having replaced or wiped the proxy, please open an issue.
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
  [Stopping the pump](control.md#stopping-the-pump).
- **Repair "… may be running below your minimum".** A change went wrong halfway, or the pump was
  started with a low setpoint. Check the pump. The
  notice closes once a reading shows it at or above your minimum.
- **Repair "… isn't counting its short runs".** The pump's power is cut before it saves its
  operating time. The pump is fine: see [Pumps whose power is switched](switched-pumps.md).
- **"Couldn't read the pump" when you allow control.** The pump has to be powered, in range and not
  connected to the Grundfos GO app at that moment.
- **Pairing says "the pump paired but did not answer".** Some ALPHA3 pumps encrypt and then
  never answer until they're reset to factory settings (esphome/issues#4736). Switch the pump off and on, then try again.
- **The values look odd.** Check that they still do on the latest release, and compare them with the
  Grundfos GO app: only you can do that. The two can't be connected at once, so note what the app
  shows, tap *Disconnect*, then look at the next reading. If they differ, download the diagnostics (device page → ⋮ → Download diagnostics).
  They include the raw frames, the proxies that hear the pump with their signal strength, and
  which optional values the pump answered. Attach them to an issue, with what the app showed.
- Turn on debug logging (integration page → ⋮ → Enable debug logging) to see each reading's
  proxy, timings and connection events. It covers `custom_components.grundfos_ble`,
  `grundfos_ble` and `ble_bond`. To see every frame sent and received, also set
  `ble_bond.frames` to debug (Developer tools → Actions → `logger.set_level`). This integration
  shortens Bluetooth addresses in its log lines to their last two bytes, and shows proxies by
  their shortened address, not their name. Home Assistant's own Bluetooth log lines
  (`habluetooth`, `bleak`) still show full addresses and proxy names, so check a log before you
  paste it into an issue.
- Before you open an issue, see [what to include](../SUPPORT.md#reporting-a-problem).
