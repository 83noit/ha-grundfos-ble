# Changelog

Notable changes, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.8.0b1] - 2026-12-30

Beta: control for the ALPHA3. As on the ALPHA2 GO, nothing can be changed until you allow it in
*Configure*.

### Added

- Control of an ALPHA3: its control mode, setpoints and AutoNight, and starting and stopping it.
  Thanks to [@prapse](https://github.com/prapse), who ran the library's write test on an ALPHA3
  25-60 180 ([grundfos-ble#8](https://github.com/83noit/grundfos-ble/issues/8)). See
  [Controlling the pump](docs/control.md).

### Changed

- The *Start* button is also there when the pump says it runs but its motor stands still.
- Requires grundfos-ble 0.9.0b2.

## [0.7.0] - 2026-12-29

For pumps whose power is switched by a plug, relay or thermostat: what happens to their counters, a
notice when the operating time misses short runs, and ways to get better totals. Plus shorter
documentation, split into pages.

### Added

- A repair notice when the operating time keeps missing the pump's short runs because its power is
  cut before it saves them. It appears after three such runs, only if you have that sensor turned
  on, and links to what you can do. If you ignore it, it stays ignored.
- A template sensor in the docs that estimates the operating time with the short runs included, for
  pumps whose power is switched.

### Changed

- *Operating time since commissioning* is off by default on newly added pumps, because it can stay
  far too low when the pump's power is switched. Pumps you already have keep it. See
  [Pumps whose power is switched](docs/switched-pumps.md), a new page
  ([#16](https://github.com/83noit/ha-grundfos-ble/issues/16)).
- *Learn more* on the notice about data this version can't read now explains how to report a problem,
  instead of opening the list of issues.
- The README is shorter: control, troubleshooting and several proxies have their own pages in
  [docs](docs/README.md).
- [CONTRIBUTING.md](CONTRIBUTING.md) and the bug report form ask you to try the latest release and
  compare values with the Grundfos GO app first.

### Fixed

- Home Assistant no longer warns that the energy or the operating time is "not strictly
  increasing". The pump can fall back to an older value of these after a power cut, so they and the
  powered time are now recorded as totals that can go down.

## [0.6.0] - 2026-12-28

Everything in 0.6.0b1 to 0.6.0b3 below: control of an ALPHA2 GO, off until you allow it, and
steadier Bluetooth connections. Upgrading changes nothing on the pump by itself. The ALPHA HWR and
the ALPHA3 stay read-only. Plus:

### Changed

- The repair for a proxy that forgets its pairing now says to update the proxy to ESPHome 2026.11
  or newer, which has the fix.
- Needs grundfos-ble 0.8.0.

## [0.6.0b3] - 2026-12-27

Beta: steadier Bluetooth connections, above all with several pumps or a slow proxy. What Home
Assistant can control is as in 0.6.0b2. Needs grundfos-ble 0.8.0b3. Only tried against simulated
pumps so far. Several of these problems were first found and solved in rvdbijl's fork.

### Added

- The integration now tells Home Assistant and HACS its categories (climate and water) and that it
  connects over Bluetooth.
- Pumps that share a proxy take turns at the Bluetooth connection instead of competing for it. A
  pump that hangs holds the others up for 20 seconds at most, a change goes ahead of waiting
  readings, and readings wait while a pump nearby is being paired.

- The diagnostics give the interval between readings that applies now, which is longer while the pump
  has to be paired again.

### Changed

- Pairing no longer ends at the first press that doesn't work: for a minute, every press of the button
  gets a new try. It still ends at once when pressing again can't help.
- The request to pair again appears after at least three refused connections over ten minutes or
  more, no longer after three in a row, and closes as soon as the pump answers. The notice about a
  proxy that forgets the pairing waits for the same, no longer for a single refusal.

### Fixed

- A change whose connection fails before anything was sent is tried once more, all checks included. A
  change that may have reached the pump is still never sent again.
- A pump that keeps announcing a button press long after it is read again. Polling now pauses for ten
  seconds after a press, not for as long as the pump announces it.
- Readings that a slow proxy delivers in pieces more than half a second apart are no longer lost.
- A reading whose connection drops while it is being set up is tried once more straight away.
- Pairing no longer removes a local adapter's bond on account of a button press it didn't see happen.

## [0.6.0b2] - 2026-12-23

Beta: the controls of 0.6.0b1, now tried on a real ALPHA2 GO. They work as they did. Needs
grundfos-ble 0.8.0b2, as 0.6.0b1 did.

### Changed

- The diagnostics give each mode's minimum with its name and unit, and the time of the last change.
- The README says which controls have been tried on a real ALPHA2 GO.

## [0.6.0b1] - 2026-12-23

Beta: control of an ALPHA2 GO, off until you allow it. Upgrading changes nothing by itself. Needs
grundfos-ble 0.8.0b2. Only tried against a simulated pump so far.

### Added

- *Allow control* in the options, for the ALPHA2 GO. You choose the control modes Home Assistant may
  select, a minimum for each one that has a setpoint, and whether it may change the flow limiters,
  switch AutoNight and stop the pump. This is not a safety device: see the README.
- With control allowed: a select for the control mode, a number per mode for its setpoint, a Start
  button, and *Flow limiter active*, which shows that a limiter is holding the pump back. If you
  allow them: a Stop button, an AutoNight switch, and switches and limits for the flow limiters.
- The `grundfos_ble.set_operation` action sets a mode and its setpoint together, and fails when the
  pump can't be reached.
- With control allowed, repair notices while the pump is stopped, and when a change may have left it
  running below your minimum.

### Changed

- Changing the options reloads the integration.
- A pump paired before 0.5.0b3 is asked what kind it is before control can be allowed.

## [0.5.0] - 2026-12-22

Everything in 0.5.0b1 to 0.5.0b4 below. The ALPHA3 support is confirmed by the owner of an
ALPHA3 25-40 180, whose pump Home Assistant reads every minute through a local USB adapter
([#13](https://github.com/83noit/ha-grundfos-ble/issues/13)). Plus:

### Changed

- Needs grundfos-ble 0.7.0. It takes any ble-bond 1.x from 1.2.0 instead of exactly 1.2.0, so
  a new ble-bond 1.x no longer waits for a release of this integration.
- The README and *Asking for a new pump* no longer call the ALPHA3 support a beta, and the
  README says a local USB adapter has worked.

## [0.5.0b4] - 2026-12-19

Beta: the "now supported" repair gets as long to connect as a poll, and logs why it fails.
Needs grundfos-ble 0.7.0b2 and ble-bond 1.2.0, as 0.5.0b3 did.

### Fixed

- The repair that converts a data-collection entry once its pump is supported could time out:
  it allowed 5 s to connect, the time meant for pairing right after the pump's button is
  pressed, while no button is pressed for the repair. It now gets a poll's 10 s and two
  attempts, and a failure is logged with the reason and the adapter or proxy it went through
  (#13).

## [0.5.0b3] - 2026-12-19

Beta: reads the ALPHA3 (family 52, type 1). Needs grundfos-ble 0.7.0b2 and ble-bond 1.2.0.

### Added

- ALPHA3 pumps (family 52, type 1), in beta: flow, head, power, speed, voltage, current,
  control mode, setpoint, alarms, warnings, AutoNight, statistics and energy. Built from an
  ALPHA3 25-40 180's recording checked against the Grundfos GO app; thanks to the reporters of
  #13. An ALPHA3 added for data collection is offered for conversion by its repair notice.

### Changed

- Pairing stores the pump's family and type, and polls read the pump with the library's
  profile for it. Entries paired earlier keep reading as an ALPHA2 GO, which the ALPHA HWR
  shares.
- A sensor the pump's profile can never fill is not created: an ALPHA3 gets no electronics
  temperature sensor.

## [0.5.0b2] - 2026-12-19

Beta, fixing *Reconfigure* for a pump added for data collection, which 0.5.0b1 asked ALPHA3
owners to use. Needs grundfos-ble 0.7.0b1 and ble-bond 1.2.0, as before.

### Fixed

- Reconfigure on a pump added for data collection no longer hangs on the pairing screen. It
  failed before waiting for the button, so such a pump could not be recorded again.

## [0.5.0b1] - 2026-12-19

Beta, so owners of an ALPHA3 (family 52, type 1) can record it fully from Home Assistant for
their new-pump request. Needs grundfos-ble 0.7.0b1 and ble-bond 1.2.0.

### Changed

- Recording a pump this integration doesn't support yet now asks it every object grundfos-ble
  knows, whatever type it answers with. Before, an ALPHA3's recording stopped after the
  operation state, because it answers some objects under another type than an ALPHA2 GO.
- A reply of another object type than expected now costs a second instead of ten, then the link
  is brought up again as after a timeout.

## [0.4.0] - 2026-12-02

ALPHA HWR pumps on older pump software show their readings again; they answer the motor state
in a version 0.3.0 could not read, and showed no values. Thanks to
[@rvdbijl](https://github.com/rvdbijl), who tracked this down on their own ALPHA 15-58 pumps,
fixed it in their fork, and recorded the data that the fix and its tests are built on
([#8](https://github.com/83noit/ha-grundfos-ble/issues/8)). The integration also copes better
with the next pump software update.

### Added

- The pump's software versions are read again on the first reading after Home Assistant
  starts, once a day, and when the pump sends data this version can't read. A change is logged
  and shown on the device page, and the repair issue names the new software. Before, they were
  read only when the pump was paired.
- A repair issue says when the pump sends data in a version this integration can't read,
  which usually follows a pump software update. It names the data and the pump software, says
  that re-pairing won't help, and closes by itself once the data can be read. A poll that fails
  for this reason no longer raises the "has not answered for an hour" issue, which sent you to
  re-pair. The diagnostics keep the pump's reply under `unreadable_objects`.

### Changed

- Needs grundfos-ble 0.6.0, which reads the motor state of an ALPHA HWR on older pump software
  (version 2 as well as 3).

### Fixed

- When the pump answers the process values (flow, head) or the motor state (power, speed,
  voltages) in a form this version can't read, the other one's sensors keep working; only
  those of the unreadable object show unknown. Before, the whole pump went unavailable, as an
  ALPHA HWR on older pump software did ([#8](https://github.com/83noit/ha-grundfos-ble/issues/8)).

## [0.3.0] - 2026-11-25

Everything in 0.3.0b1 and 0.3.0b2 below. The ALPHA HWR support is confirmed by the owner of an
ALPHA 15-58F, whose pump was discovered, paired and showed every sensor
([#5](https://github.com/83noit/ha-grundfos-ble/issues/5)). Plus:

### Changed

- Needs grundfos-ble 0.5.0.
- The README, the support notes and *Asking for a new pump* name the ALPHA HWR and no longer
  send you to a beta.

## [0.3.0b2] - 2026-11-24

Beta, for owners of an ALPHA HWR to try. Needs grundfos-ble 0.5.0b2.

### Added

- The ALPHA HWR (family 52, type 7, for example an ALPHA 15-58F) can be added, through the
  grundfos-ble version that recognises it. It reads the same values as the ALPHA2 GO, checked
  against a recording from one pump. It has no AutoNight, and its electronics temperature stays
  unknown.
- The control mode sensor knows the rest of the GENIbus modes, including the ALPHA HWR's
  temperature range.

## [0.3.0b1] - 2026-11-24

Beta, so owners of a pump this integration doesn't support yet can record it from Home
Assistant. Needs grundfos-ble 0.5.0b1.

### Added

- A pump this integration can't read yet can be added from *Add integration* for data
  collection. It pairs once, records what the pump answers (for up to a minute), creates no
  sensors, and raises a notice explaining how to send the diagnostics file in an issue. When an
  update supports the pump, the notice offers to set it up with its sensors, using the pairing
  it already has.
- Diagnostics include the frames recorded while pairing, in grundfos-ble's fixture format,
  without the pump's address, serial number or name.

### Changed

- The README is rewritten in plainer English, along with this changelog and the support notes.
  On the way, the support notes now list `ble_bond` in the debug logging, and the README names
  `pytest-homeassistant`, which the tests have used since 0.2.0.
- Needs grundfos-ble 0.4.0, which adds a command line the integration doesn't use. Nothing
  changes for you.

## [0.2.1] - 2026-11-16

Everything in 0.2.1b1 below, checked on the real pump, plus:

### Changed

- "Enable debug logging" on the integration page now covers `ble_bond` too, which logs each
  connection's events. Every frame sent and received goes to `ble_bond.frames`, which stays off
  unless you set it to debug. Needs ble-bond 1.1.0, pinned so an existing install updates.

## [0.2.1b1] - 2026-11-16

Beta, to check the new link package on real hardware before 0.2.1.

### Changed

- Needs grundfos-ble 0.3.0, which now takes its Bluetooth link (pairing, noting which proxy
  each attempt used, the BlueZ pairing agent, one request at a time) from the new shared
  package [ble-bond](https://github.com/83noit/ble-bond). Nothing changes for you.

## [0.2.0] - 2026-11-16

Needs grundfos-ble 0.2.0. Everything in 0.2.0b1 and 0.2.0b2 below, tested on a real ALPHA2 GO,
plus:

### Changed

- Log lines from this integration shorten Bluetooth addresses to their last two bytes, and the
  "cannot read the pump" line shows each proxy by its shortened address instead of its name.
  The pump's name stays, since that's how you tell pumps apart.

### Fixed

- Diagnostics no longer call `device_registry.async_get_device`, which Home Assistant 2026.11
  deprecates and 2027.8 removes. A local adapter's model and firmware version are now found
  through its Bluetooth entry, the same way as a proxy's.

## [0.2.0b2] - 2026-11-16

Beta, with fixes from testing 0.2.0b1 on the real pump.

### Fixed

- Diagnostics now find each ESPHome proxy's model and firmware version. They looked the proxy
  up by its Bluetooth MAC address, but ESPHome registers the device under its Wi-Fi MAC
  address. Now they follow Home Assistant's own link from the proxy's Bluetooth entry to its
  device.
- Diagnostics keep what the last reading read, how long it took and which proxy it went
  through after the pump stops advertising, instead of showing an empty list.
- No reading starts when the pump's last advertisement is more than 20 s old. A pump switched
  off by a thermostat or timer still got polled once, about 25 s after the power went, which
  only added a failure against the proxy.

### Added

- Debug logging shows each reading's proxy, how long connecting and the whole reading took,
  and what it read.

## [0.2.0b1] - 2026-11-16

Beta, for testing on real hardware before 0.2.0. Needs grundfos-ble 0.2.0.

### Added

- Repair issues for a proxy that forgets its pairing right after making it (ESP-IDF 5.5.6,
  ESPHome 2026.10), for a proxy whose ESPHome can't pair, and for an hour of failed readings
  while the pump can be heard. Each one closes after the next good reading. A forgetful proxy
  no longer sends you round the "pair again" loop every few minutes.
- Diagnostics list each proxy's model and firmware version, and what the last reading read.
- Adding an unsupported Grundfos pump by hand now tells you its family and type numbers, as
  the README promised. Automatic discovery can't show them.
- Removing the entry lets Home Assistant discover the pump again.

### Changed

- **The "Shaft power" sensor is now "DC power"** (`dc_power`). The value is probably the DC
  power the Grundfos GO app shows. The entity keeps its ID and history.
- Entities go unavailable after three failed readings in a row instead of two.
- A refusal only counts towards "pair again" when the attempt went through the proxy that holds
  the pairing, as Home Assistant reports it for each attempt, not just whenever that proxy can
  hear the pump.
- Re-pairing keeps the optional values the pump had unless it now says it doesn't have them,
  and only removes those entities. A garbled or missing answer no longer drops entities.
- Pairing notes the proxy the pairing connection really went through.
- Whether the pump is there is now judged only by advertisements from proxies that can connect
  to it.
- Development: the tests run on Home Assistant 2026.11 with `pytest-homeassistant`, which
  replaces the deprecated `pytest-homeassistant-custom-component`. CI pins its actions to
  commit SHAs, checks the workflows with zizmor, and gets weekly Dependabot updates once a
  release is a week old.
- On a local BlueZ adapter, the host's bond is only removed when the pump turns it down inside
  the button window, and then pairing is tried once more. Giving up on *Reconfigure* halfway no
  longer leaves the adapter without a bond.

### Fixed

- An optional value (alarms, warnings, operation, limiters, statistics, temperatures, energy)
  that a reading couldn't get kept showing the previous reading's value as if it were current.
  It now shows as unavailable for that reading. If the connection drops during these reads,
  it's tried once more on a fresh connection, starting from the value that failed. A value that
  keeps getting no answer is skipped for 1, 2, 4 … 32 readings, instead of using up the time
  every later value needs.
- Pairing failed, after the pump had already bonded, when one optional value didn't answer
  while the integration was checking what the pump has; every retry added another bond. That
  check now carries on without it.
- A timeout after a successful pairing was reported as a missed button window. Now it's tried
  once more on a fresh connection, and otherwise reported as "the pump paired but did not
  answer".
- A pairing flow could start while a reading still had the pump's connection; now it waits for
  the reading to finish. A reading still running when the integration unloads is cancelled, so
  it can't start re-pairing for an entry that's gone.
- Diagnostics could include the names of your Bluetooth proxies, through Home Assistant's text
  about how the pump can be reached. They're now swapped for redacted addresses.
- Every connection waits 0.5 s after subscribing, through proxies too. ESPHome found first
  requests getting lost without it (grundfos-ble 0.2.0).
- The README said readings take under five seconds, and named `grundfos-ble` 0.1.0.

## [0.1.4] - 2026-11-15

### Fixed

- On a local Bluetooth adapter, most polls connected and then got no answer
  ([#1](https://github.com/83noit/ha-grundfos-ble/issues/1)). Each connection there now waits
  for BlueZ to finish setting up the link, and lets it settle before the first request: the two
  likeliest causes. When a request goes unanswered, the log now says whether nothing came back
  or only pieces of a reply. Nothing changes on proxies (grundfos-ble 0.1.3).
- A reply can take up to 10 s instead of 8 s, longer than the 8 s link supervision timeout
  (how long the link waits before it gives up on a quiet partner) (grundfos-ble 0.1.3).
- A poll can take up to 75 s instead of 60 s, so its retry on a fresh connection isn't cut
  short now that replies can take up to 10 s (grundfos-ble 0.1.3).

## [0.1.3] - 2026-11-14

### Added

- The diagnostics, and the log line when the pump can't be read, include Home Assistant's own
  view of the Bluetooth paths to the pump: which adapters and proxies hear it, whether they can
  connect, their connection failures and free slots.

### Fixed

- The "Pair again" repair kept opening on a local Bluetooth adapter whose link kept stalling or
  dropping, even though the bond was fine. Polls that connect and then get no answer, or lose
  the connection, now only count as failed polls. Only the pump turning down the encrypted
  connection raises the repair. An open repair slows polling to every 10 minutes, so this also
  shortens the gaps in the history ([#3](https://github.com/83noit/ha-grundfos-ble/issues/3)).
- A poll that retries on a fresh connection now waits a moment first, so the Bluetooth stack
  can settle after the failed one.
- Setup closes a connection to the pump that an earlier run left open on a local adapter. The
  pump only serves one client at a time, so a link like that would make every poll fail.
- A link that stalls for a moment is now waited out instead of dropped: each reply can take up
  to 8 s, longer than the link supervision timeout (grundfos-ble 0.1.2).
- Each connection attempt within a poll now goes through whichever adapter or proxy hears the
  pump best right then (grundfos-ble 0.1.2).

## [0.1.2] - 2026-11-11

### Fixed

- Pairing through a local Linux Bluetooth adapter failed with "Authentication Failed". Home
  Assistant doesn't register a BlueZ pairing agent, so BlueZ turned down the pump's request.
  grundfos-ble 0.1.1 registers one while it pairs, and a refused pairing there now counts as a
  missed button window and raises a repair, just like through a proxy
  ([#1](https://github.com/83noit/ha-grundfos-ble/issues/1)).
- Re-pairing through a local adapter could never work while the host kept an old bond: BlueZ
  reconnected with the old keys instead of pairing. Pairing now deletes the host's bond first.

## [0.1.1] - 2026-11-09

### Fixed

- Entities could stay unavailable after a long power cut, even though the pump was advertising
  again, if a scanner that can't connect heard it before a proxy that can.
- Diagnostics no longer include the pump's name in the last error message.

## [0.1.0] - 2026-11-09

### Added

- First public release: reads a Grundfos ALPHA2 GO over Bluetooth LE through an ESPHome
  Bluetooth proxy. Read-only.

[Unreleased]: https://github.com/83noit/ha-grundfos-ble/compare/v0.8.0b1...HEAD
[0.8.0b1]: https://github.com/83noit/ha-grundfos-ble/compare/v0.7.0...v0.8.0b1
[0.7.0]: https://github.com/83noit/ha-grundfos-ble/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/83noit/ha-grundfos-ble/compare/v0.6.0b3...v0.6.0
[0.6.0b3]: https://github.com/83noit/ha-grundfos-ble/compare/v0.6.0b2...v0.6.0b3
[0.6.0b2]: https://github.com/83noit/ha-grundfos-ble/compare/v0.6.0b1...v0.6.0b2
[0.6.0b1]: https://github.com/83noit/ha-grundfos-ble/compare/v0.5.0...v0.6.0b1
[0.5.0]: https://github.com/83noit/ha-grundfos-ble/compare/v0.5.0b4...v0.5.0
[0.5.0b4]: https://github.com/83noit/ha-grundfos-ble/compare/v0.5.0b3...v0.5.0b4
[0.5.0b3]: https://github.com/83noit/ha-grundfos-ble/compare/v0.5.0b2...v0.5.0b3
[0.5.0b2]: https://github.com/83noit/ha-grundfos-ble/compare/v0.5.0b1...v0.5.0b2
[0.5.0b1]: https://github.com/83noit/ha-grundfos-ble/compare/v0.4.0...v0.5.0b1
[0.4.0]: https://github.com/83noit/ha-grundfos-ble/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.3.0
[0.3.0b2]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.3.0b2
[0.3.0b1]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.3.0b1
[0.2.1]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.2.1
[0.2.1b1]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.2.1b1
[0.2.0]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.2.0
[0.2.0b2]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.2.0b2
[0.2.0b1]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.2.0b1
[0.1.4]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.1.4
[0.1.3]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.1.3
[0.1.2]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.1.2
[0.1.1]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.1.1
[0.1.0]: https://github.com/83noit/ha-grundfos-ble/releases/tag/v0.1.0
