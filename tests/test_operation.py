"""Control modes, setpoints, start and stop, and the action that sets mode and setpoint."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
import pytest
import yaml

from custom_components.grundfos_ble.button import BUTTONS
from custom_components.grundfos_ble.const import (
    CONF_COLLECT_ONLY,
    DOMAIN,
    ISSUE_BELOW_MINIMUM,
    ISSUE_STOPPED,
    OPT_ALLOW_STOP,
    OPT_MINIMUMS,
    OPT_MODES,
)
from custom_components.grundfos_ble.control import mode_name, refusal
from grundfos_ble import (
    ALPHA2_GO,
    ALPHA3,
    ALPHA_HWR,
    ControlMode,
    NotSupported,
    OperationState,
    RefusalReason,
    WriteRefused,
)
from grundfos_ble.genibus.objects import encode_f32

from .conftest import FakeProxyScanner
from .test_control import ALLOWED, RUNNING, Pump, _entry, _load, _state
from .test_control import pump as pump

INTEGRATION = Path(__file__).parent.parent / "custom_components" / "grundfos_ble"
OPTIONS: dict[str, Any] = {
    **ALLOWED,
    OPT_MODES: ["constant_curve", "constant_pressure", "cp_autoadapt"],
    OPT_MINIMUMS: {"constant_curve": 2500.0, "constant_pressure": 3.0},
}
SELECT = "select.test_pump_control_mode"
SPEED = "number.test_pump_constant_curve_setpoint"
HEAD = "number.test_pump_constant_pressure_setpoint"
START, STOP = "button.test_pump_start", "button.test_pump_stop"
MODE_REQUEST, SPEED_OBJECT, HEAD_OBJECT = "86/10", "86/14", "86/16"
METRE = 9804.0


def _store(pump: Pump, ref: str, setpoint: float) -> None:
    data = pump.data(ref)
    pump.put(ref, data[:2] + encode_f32(setpoint) + data[6:])


def _press_panel(pump: Pump, mode: int, setpoint: float) -> None:
    """Someone chooses another mode at the pump."""
    request, running = pump.data(MODE_REQUEST), pump.data(RUNNING)
    pump.put(MODE_REQUEST, request[:2] + bytes((mode,)) + request[3:])
    pump.put(RUNNING, running[:2] + bytes((mode,)) + encode_f32(setpoint))


async def _select(hass: HomeAssistant, option: str) -> None:
    await hass.services.async_call(
        "select", "select_option", {"entity_id": SELECT, "option": option}, blocking=True
    )


async def _set(hass: HomeAssistant, entity_id: str, value: float) -> None:
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True
    )


async def _operate(hass: HomeAssistant, entry: Any, **data: Any) -> Any:
    return await hass.services.async_call(
        DOMAIN,
        "set_operation",
        {"config_entry_id": entry.entry_id, **data},
        blocking=True,
        return_response=True,
    )


def _notice(hass: HomeAssistant, entry: Any, issue: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{issue}_{entry.entry_id}")


# --- Mode ---


async def test_selecting_a_mode_shows_it_and_its_number(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    await _load(hass, _entry(OPTIONS), proxy)
    state = hass.states.get(SELECT)
    assert state is not None
    assert state.state == "constant_curve"
    assert state.attributes["options"] == ["constant_pressure", "constant_curve", "cp_autoadapt"]
    assert _state(hass, HEAD) == "unavailable"
    _store(pump, HEAD_OBJECT, 4 * METRE)
    await _select(hass, "constant_pressure")
    assert [ref for ref, _ in pump.sets] == [MODE_REQUEST]
    assert _state(hass, SELECT) == "constant_pressure"
    assert float(_state(hass, HEAD)) == 4.0
    assert _state(hass, SPEED) == "unavailable"


async def test_a_mode_stored_below_the_minimum_is_refused_in_the_owners_units(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    """The panel may have overwritten the stored setpoint since it was last read."""
    await _load(hass, _entry(OPTIONS), proxy)
    _store(pump, HEAD_OBJECT, 1.5 * METRE)
    with pytest.raises(ServiceValidationError) as err:
        await _select(hass, "constant_pressure")
    assert err.value.translation_key == "refused_stored_below_minimum"
    assert err.value.translation_placeholders is not None
    assert err.value.translation_placeholders["value"] == "1.5 m"
    assert err.value.translation_placeholders["low"] == "3 m"
    assert pump.sets == []


@pytest.mark.parametrize(
    ("mode", "shown"),
    [(ControlMode.PROPORTIONAL_PRESSURE, "proportional_pressure"), (200, "unrecognised")],
)
async def test_a_mode_the_owner_did_not_choose_shows_as_unknown(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump, mode: int, shown: str
) -> None:
    coordinator = await _load(hass, _entry(OPTIONS), proxy)
    _press_panel(pump, mode, 4 * METRE)
    await coordinator._async_poll()
    assert _state(hass, SELECT) == "unknown"
    assert _state(hass, "sensor.test_pump_control_mode") == shown
    assert _state(hass, SPEED) == "unavailable"


# --- Setpoint ---


async def test_a_number_spans_the_owners_minimum_to_the_pumps_maximum(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    await _load(hass, _entry(OPTIONS), proxy)
    state = hass.states.get(SPEED)
    assert state is not None
    assert (state.attributes["min"], state.attributes["max"]) == (2500, 5837)
    assert state.attributes["unit_of_measurement"] == "rpm"
    await _set(hass, SPEED, 3200)
    assert float(_state(hass, SPEED)) == 3200
    assert pump.data(RUNNING)[2] == ControlMode.CONSTANT_CURVE


async def test_a_number_never_undoes_a_mode_chosen_at_the_panel(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    await _load(hass, _entry(OPTIONS), proxy)
    _press_panel(pump, ControlMode.CONSTANT_PRESSURE, 6 * METRE)
    with pytest.raises(ServiceValidationError) as err:
        await _set(hass, SPEED, 3200)
    assert err.value.translation_key == "refused_other_control_mode"
    assert pump.sets == []
    assert _state(hass, SELECT) == "constant_pressure"  # from the refusal's own reading


# --- The action ---


async def test_the_action_reaches_a_mode_whose_stored_setpoint_is_too_low(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(OPTIONS)
    await _load(hass, entry, proxy)
    _store(pump, HEAD_OBJECT, 1.5 * METRE)
    response = await _operate(hass, entry, mode="constant_pressure", setpoint=3.5)
    assert response == {
        "outcome": "applied",
        "mode": "constant_pressure",
        "setpoint": 3.5,
        "unit": "m",
    }
    assert float(_state(hass, HEAD)) == 3.5


async def test_the_action_without_a_setpoint_only_selects_the_mode(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(OPTIONS)
    await _load(hass, entry, proxy)
    assert (await _operate(hass, entry, mode="cp_autoadapt"))["mode"] == "cp_autoadapt"
    assert [ref for ref, _ in pump.sets] == [MODE_REQUEST]


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"mode": "constant_curve", "setpoint": 2000}, "refused_below_minimum"),
        ({"mode": "constant_curve", "setpoint": 9000}, "refused_out_of_range"),
        ({"mode": "constant_flow", "setpoint": 2}, "refused_not_permitted"),
        ({"mode": "constant_level"}, "refused_not_supported"),
        ({"mode": "cp_autoadapt", "setpoint": 3}, "no_setpoint"),
    ],
)
async def test_the_action_refuses_what_is_not_allowed(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump, data: dict[str, Any], key: str
) -> None:
    entry = _entry(OPTIONS)
    await _load(hass, entry, proxy)
    with pytest.raises(ServiceValidationError) as err:
        await _operate(hass, entry, **data)
    assert err.value.translation_key == key
    assert pump.sets == []


async def test_only_the_action_reports_a_pump_out_of_reach(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(OPTIONS)
    coordinator = await _load(hass, entry, proxy)
    coordinator.advertising = False
    coordinator._async_forget_data()
    await _set(hass, SPEED, 3200)  # skipped by Home Assistant without an error
    with pytest.raises(HomeAssistantError) as err:
        await _operate(hass, entry, mode="constant_curve", setpoint=3200)
    assert err.value.translation_key == "out_of_reach"
    assert pump.sets == []


async def test_the_action_on_an_entry_without_a_pump_to_change(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry({}, **{CONF_COLLECT_ONLY: True})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await _operate(hass, entry, mode="constant_curve")
    assert err.value.translation_key == "control_off"


# --- How it can end ---


async def test_a_partial_change_names_what_the_pump_runs_now(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(OPTIONS)
    await _load(hass, entry, proxy)
    _store(pump, HEAD_OBJECT, 4 * METRE)
    pump.refuse[HEAD_OBJECT] = 4
    with pytest.raises(HomeAssistantError) as err:
        await _operate(hass, entry, mode="constant_pressure", setpoint=5)
    assert err.value.translation_key == "partial"
    assert err.value.translation_placeholders is not None
    assert err.value.translation_placeholders["mode"] == "constant pressure"
    assert err.value.translation_placeholders["setpoint"] == "4 m"
    assert _notice(hass, entry, ISSUE_BELOW_MINIMUM) is None


async def test_a_pump_left_below_the_minimum_raises_a_notice_until_a_reading_clears_it(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(OPTIONS)
    coordinator = await _load(hass, entry, proxy)
    pump.alter[SPEED_OBJECT] = lambda d: d[:2] + encode_f32(1800.0) + d[6:]
    with pytest.raises(HomeAssistantError) as err:
        await _set(hass, SPEED, 3200)
    assert err.value.translation_key == "below_minimum"
    assert err.value.translation_placeholders is not None
    assert err.value.translation_placeholders["setpoint"] == "1800 rpm"
    found = _notice(hass, entry, ISSUE_BELOW_MINIMUM)
    assert found is not None
    assert found.is_persistent
    coordinator._async_forget_data()  # a power cut doesn't close it, nor does a low reading
    await coordinator._async_poll()
    assert _notice(hass, entry, ISSUE_BELOW_MINIMUM) is not None
    _store(pump, SPEED_OBJECT, 3000.0)
    pump._run()
    await coordinator._async_poll()
    assert _notice(hass, entry, ISSUE_BELOW_MINIMUM) is None


async def test_a_setpoint_change_that_cannot_be_read_back_raises_the_notice(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(OPTIONS)
    coordinator = await _load(hass, entry, proxy)

    async def cut_off(p: Any) -> Any:
        await p.transport.disconnect()
        pump.unreachable = True
        raise TimeoutError

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write("control_mode", cut_off, mode=ControlMode.CONSTANT_CURVE)
    assert err.value.translation_key == "unknown"
    assert _notice(hass, entry, ISSUE_BELOW_MINIMUM) is not None
    pump.unreachable = False
    await coordinator._async_poll()
    assert _notice(hass, entry, ISSUE_BELOW_MINIMUM) is None


# --- Start and stop ---


async def test_stop_and_start(hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump) -> None:
    entry = _entry(OPTIONS)
    await _load(hass, entry, proxy)
    assert _state(hass, START) == "unavailable"
    await hass.services.async_call("button", "press", {"entity_id": STOP}, blocking=True)
    assert _state(hass, STOP) == "unavailable"
    assert _state(hass, SPEED) == "unavailable"  # a stopped pump reports 0 rpm
    notice = _notice(hass, entry, ISSUE_STOPPED)
    assert notice is not None
    assert notice.translation_key == "pump_stopped"
    with pytest.raises(ServiceValidationError) as err:
        await _select(hass, "constant_pressure")
    assert err.value.translation_key == "refused_stopped"
    await hass.services.async_call("button", "press", {"entity_id": START}, blocking=True)
    assert [ref for ref, _ in pump.sets] == ["STOP", "START"]
    assert _state(hass, START) == "unavailable"
    assert float(_state(hass, SPEED)) == pytest.approx(3000.2)
    assert _notice(hass, entry, ISSUE_STOPPED) is None


@pytest.mark.parametrize("readable", [True, False])
async def test_a_start_below_the_minimum_raises_the_notice(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump, readable: bool
) -> None:
    """The panel lowered the stored setpoint before the stop; a start takes what is stored."""
    entry = _entry(OPTIONS)
    coordinator = await _load(hass, entry, proxy)
    _store(pump, SPEED_OBJECT, 1800.0)
    pump._run()
    pump._command(5)
    pump.sets.clear()
    await coordinator._async_poll()
    assert _notice(hass, entry, ISSUE_BELOW_MINIMUM) is None  # not Home Assistant's doing

    async def start(p: Any) -> Any:
        result = await p.start()
        if not readable:
            pump.silent = frozenset({RUNNING})
        return result

    with patch.object(
        hass.data["entity_components"]["button"].get_entity(START),
        "entity_description",
        replace(BUTTONS[0], press_fn=start),
    ):
        await hass.services.async_call("button", "press", {"entity_id": START}, blocking=True)
    if not readable:
        assert _notice(hass, entry, ISSUE_BELOW_MINIMUM) is None
        pump.silent = frozenset()
        await coordinator._async_poll()
    assert _notice(hass, entry, ISSUE_BELOW_MINIMUM) is not None
    assert _notice(hass, entry, ISSUE_STOPPED) is None
    await _set(hass, SPEED, 3000)
    assert _notice(hass, entry, ISSUE_BELOW_MINIMUM) is None


async def test_start_is_there_without_the_stop_option(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    await _load(hass, _entry({**OPTIONS, OPT_ALLOW_STOP: False}), proxy)
    assert hass.states.get(START) is not None
    assert hass.states.get(STOP) is None


async def test_turning_everything_in_the_area_off_leaves_the_pump_alone(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump
) -> None:
    entry = _entry(OPTIONS)
    await _load(hass, entry, proxy)
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    for domain, service in (("switch", "turn_off"), ("switch", "turn_on"), ("button", "press")):
        await hass.services.async_call(domain, service, {"device_id": device.id}, blocking=True)
    assert pump.sets == []


# --- Texts ---


def _strings() -> dict[str, Any]:
    return json.loads((INTEGRATION / "strings.json").read_text("utf-8"))


@pytest.mark.parametrize("reason", list(RefusalReason))
@pytest.mark.parametrize("operation", [None, (1, 0), (1, 1), (104, 0)])
def test_every_refusal_has_a_text_and_its_values(
    reason: RefusalReason, operation: tuple[int, int] | None
) -> None:
    state = None if operation is None else OperationState(*operation, 2, 3000.0)
    key, values = refusal(WriteRefused(reason, "x", operation=state), ControlMode.CONSTANT_CURVE)
    message = _strings()["exceptions"][key]["message"]
    assert set(re.findall(r"{(\w+)}", message)) <= {"name", *values}


def test_a_control_the_pump_lacks_has_a_text() -> None:
    key, _ = refusal(NotSupported("x"), ControlMode.CONSTANT_CURVE)
    assert key in _strings()["exceptions"]


def test_the_action_and_the_options_name_every_mode_that_can_be_selected() -> None:
    names = {mode_name(mode) for p in (ALPHA2_GO, ALPHA3, ALPHA_HWR) for mode in p.controls.modes}
    services = yaml.safe_load((INTEGRATION / "services.yaml").read_text("utf-8"))
    offered = services["set_operation"]["fields"]["mode"]["selector"]["select"]["options"]
    assert set(offered) == names
    assert set(_strings()["selector"]["control_mode"]["options"]) == names


async def test_a_pump_with_settings_but_no_start_and_stop(
    hass: HomeAssistant, proxy: FakeProxyScanner, pump: Pump, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As a pump whose owner's write test left the stop out."""
    profile = replace(ALPHA2_GO, start_stop_enabled=False)
    monkeypatch.setattr("grundfos_ble.registry.alpha2go.profile_for", lambda *_: profile)
    pump._command(5)
    pump.sets.clear()
    entry = _entry(OPTIONS)
    await _load(hass, entry, proxy)
    assert hass.states.get(SELECT) is not None
    assert hass.states.get(START) is None
    assert hass.states.get(STOP) is None
    notice = _notice(hass, entry, ISSUE_STOPPED)
    assert notice is not None
    assert notice.translation_key == "pump_stopped_no_start"
