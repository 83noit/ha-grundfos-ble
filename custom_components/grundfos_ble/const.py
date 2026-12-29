"""Constants for the Grundfos Bluetooth integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "grundfos_ble"

CONF_MODEL: Final = "model"
CONF_SERIAL_NUMBER: Final = "serial_number"
CONF_SOFTWARE_VERSION: Final = "software_version"
CONF_BLE_SOFTWARE_VERSION: Final = "ble_software_version"
CONF_UNIT_NAME: Final = "unit_name"
CONF_CAPABILITIES: Final = "capabilities"
CONF_PAIRED_SOURCE: Final = "paired_source"
CONF_PAIRED_AT: Final = "paired_at"
CONF_COLLECT_ONLY: Final = "collect_only"
"""Set on an entry for a pump this integration can't read yet: it only holds a capture."""
CONF_FAMILY: Final = "family"
CONF_TYPE: Final = "type"
CONF_CAPTURE: Final = "capture"
"""Frames recorded while pairing, in grundfos-ble's fixture format (one string per line)."""

OPT_SCAN_INTERVAL: Final = "scan_interval"
DEFAULT_SCAN_INTERVAL: Final = 60
MIN_SCAN_INTERVAL: Final = 15
MAX_SCAN_INTERVAL: Final = 600

OPT_ALLOW_CONTROL: Final = "allow_control"
"""Nothing on the pump can be changed without this; absent (off) until the owner turns it on."""
OPT_MODES: Final = "control_modes"
"""Names of the control modes Home Assistant may select."""
OPT_MINIMUMS: Final = "minimum_setpoints"
"""Lowest setpoint per control mode name, in metres, rpm or m³/h."""
OPT_ALLOW_FLOW_LIMITERS: Final = "allow_flow_limiters"
OPT_ALLOW_AUTONIGHT: Final = "allow_autonight"
OPT_ALLOW_STOP: Final = "allow_stop"

BUTTON_WAIT_TIMEOUT: Final = 60.0
"""Seconds the pairing step waits for a press of the pump's Bluetooth button that works."""
BUTTON_FLAG_MAX_AGE: Final = 1.0
"""A button-flag advertisement older than this has used up too much of the 3 s window."""
BUTTON_WINDOW: Final = 4.0
"""Seconds the pump shows the button flag after a press; it accepts pairing inside that."""
PAIR_CONNECT_TIMEOUT: Final = 5.0
BUTTON_HOLD: Final = 10.0
"""Seconds polling leaves the pump alone after a button press, for whoever is pairing with it.

Not for as long as the pump shows the flag: some keep it up long after the press."""
CAPTURE_TIMEOUT: Final = 60.0
"""Most seconds spent recording an unsupported pump while pairing; what was recorded is kept."""

MAX_PAIRING_FAILURES: Final = 3
"""Polls refused at the encryption step, with no encrypted link in between, before the owner is
asked to do something about the pairing."""
REFUSAL_PERIOD: Final = 600.0
"""Seconds those refusals have to span: a few in a row can be the proxy having a bad moment."""
REAUTH_BACKOFF: Final = 600
"""Seconds between polls while re-pairing is outstanding, so a recovery is still noticed."""
ADVERT_STALE_SECONDS: Final = 40.0
"""With no advertisement for this long the pump is treated as gone (it advertises every ~8 s)."""
RETRY_PAUSE: Final = 0.25
"""Seconds to let the Bluetooth stack settle before a poll retries on a fresh link."""
POLL_TIMEOUT: Final = 75.0
"""Upper bound on one poll, connection attempts included.

Above the worst case of two links, each with a retried connect (2 x 10 s), the settle pause and
one 10 s request timeout (~62 s), so the retry on a fresh link is not cut short.
"""
POLL_ADVERT_MAX_AGE: Final = 20.0
"""Seconds since the last connectable advert beyond which no poll starts.

The pump advertises every ~8 s, so an advert this old most likely means it lost power (a
thermostat or timer cut it); polling then only adds a failure against the proxy. The pump is
declared gone later, after ADVERT_STALE_SECONDS."""
WRITE_TIMEOUT: Final = 120.0
"""Upper bound on one change once connected, a second try included. A change confirms itself well
inside it; one that is cut off counts as unknown."""
READ_BACK_TIMEOUT: Final = 40.0
"""Most seconds spent reading the pump right after a change, a reconnection included."""
LINK_TIMEOUT: Final = 300.0
"""How long pairing waits for the link: longer than a change may hold it, with a second try, its
read-back and its wait for a turn at the radio."""
FAILURES_BEFORE_UNAVAILABLE: Final = 3
"""Consecutive failed polls before entities report unavailable (one or two misses are noise)."""
FORGETFUL_PROXY_WINDOW: Final = 1800.0
"""Seconds after pairing in which a refusal on the bonded path, after a good poll, means the
proxy forgot the bond (ESP-IDF 5.5.6 does so after one session)."""
OUTAGE_ISSUE_AFTER: Final = 3600.0
"""Seconds of failed polls, while the pump is heard and connectable, before a repair issue."""
SOFTWARE_CHECK_INTERVAL: Final = 86400.0
"""Seconds between reads of the pump's software versions, to notice a software update. They are
also read on the first poll after start-up and when the pump sends data this version can't
read."""
SOFTWARE_CHECK_RETRY: Final = 3600.0
"""Seconds before a failed software read prompted by unreadable data is tried again."""
SOFTWARE_CHECK_TIMEOUT: Final = 10.0
"""Most seconds the software read may add to a poll, which must end within POLL_TIMEOUT."""
MAX_SILENT_BACKOFF: Final = 32
"""Most polls an optional object that went silent is skipped for (1, 2, 4 ... 32)."""
UNCOUNTED_RUNS_BEFORE_ISSUE: Final = 3
"""Runs in a row missing from the pump's operating time before a repair issue."""
SAVED_TIME_TOLERANCE: Final = 2
"""Seconds the saved operating time may seem to move, as the pump rounds both its counters."""

ISSUE_PROXY_FORGETS_BOND: Final = "proxy_forgets_bond"
ISSUE_PROXY_CANNOT_PAIR: Final = "proxy_cannot_pair"
ISSUE_UNREACHABLE: Final = "unreachable"
ISSUE_COLLECT_ONLY: Final = "collect_only"
ISSUE_NOW_SUPPORTED: Final = "now_supported"
ISSUE_UNKNOWN_DATA_VERSION: Final = "unknown_data_version"
ISSUE_STOPPED: Final = "pump_stopped"
ISSUE_STOPPED_NO_START: Final = "pump_stopped_no_start"
"""The same notice's text for a pump this release can't start."""
ISSUE_BELOW_MINIMUM: Final = "below_minimum"
ISSUE_RUNS_NOT_COUNTED: Final = "runs_not_counted"
REPORTING_URL: Final = (
    "https://github.com/83noit/ha-grundfos-ble/blob/main/SUPPORT.md#reporting-a-problem"
)
NEW_PUMP_URL: Final = "https://github.com/83noit/ha-grundfos-ble/blob/main/docs/new-pump.md"
SWITCHED_PUMPS_URL: Final = (
    "https://github.com/83noit/ha-grundfos-ble/blob/main/docs/switched-pumps.md"
)

CAP_OPERATION: Final = "operation"
CAP_ALARMS: Final = "alarms"
CAP_WARNINGS: Final = "warnings"
CAP_STATISTICS: Final = "statistics"
CAP_TEMPERATURES: Final = "temperatures"
CAP_ENERGY: Final = "energy"
CAP_AUTONIGHT: Final = "autonight"
CAP_MAX_FLOW_LIMITER: Final = "max_flow_limiter"
CAP_MIN_FLOW_LIMITER: Final = "min_flow_limiter"
