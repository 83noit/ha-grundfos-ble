# When several proxies hear the pump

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
