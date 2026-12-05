"""Real HA entities, service dispatch and storage; pump traffic is simulated."""

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grundfos_ble.alpha3_modes import StateUncertain

DOMAIN = "grundfos_ble"
PUMP = "AA:BB:CC:DD:00:01"
SOURCE = "00:00:00:00:00:01"
PREFIX = "custom_components.grundfos_ble"
DATA = {
    "address": PUMP,
    "paired_source": SOURCE,
    "collect_only": True,
    "family": 52,
    "type": 1,
    "model": "6m GSC ALPHA3 B",
    "software_version": "99365052V01.00.06.00429",
    "ble_software_version": "99365068V03.00.06.00001",
}


def states(mode):
    values = {
        "86/6": {"reference": "86/6", "payload_hex": f"0000{mode:02x}46de45a6"},
        "86/8": {"reference": "86/8", "payload_hex": f"0100{mode:02x}46de45a6"},
        "86/10": {"reference": "86/10", "payload_hex": f"0006{mode:02x}7fffffff"},
    }
    for value in values.values():
        raw = bytes.fromhex(value["payload_hex"])
        value.update(byte_0=raw[0], byte_1=raw[1], byte_2=raw[2])
    return values


def snapshot(mode=14):
    return {
        "flow_m3h": 1.0,
        "head_m": 2.8,
        "power_w": 20.0,
        "speed_rpm": 3700.0,
        "voltage_v": 230.0,
        "current_a": 0.1,
        "last_success": datetime.now(UTC),
        "states": states(mode),
        "control_mode_code": mode,
        "operation_mode_code": 0,
        "control_source_code": 1,
        "effective_setpoint_pa": 28800.0,
        "cp_setpoint_pa": 30000.0,
        "cp_limit_min_pa": 14706.0,
        "cp_limit_max_pa": 44118.0,
        "cp_limit_default_pa": 29412.0,
        "autonight": "off",
        "alarm_count": 0,
        "alarm_codes": [],
        "warning_count": 1,
        "warning_codes": [7],
        "starts_last_24h": 1,
        "power_ups": 291,
        "energy_kwh": 44.99931185,
        "operating_time_s": 7530805,
        "start_count": 290,
    }


def entry_entities(hass, entry):
    return er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)


def entity_id(hass, entry, suffix):
    return next(
        e.entity_id for e in entry_entities(hass, entry) if e.unique_id == f"{PUMP}_alpha3_{suffix}"
    )


async def setup(hass, *, controls=True):
    options = {"alpha3_live": True}
    if controls is not None:
        options["alpha3_controls"] = controls
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=PUMP, title="Test ALPHA3", data=DATA, options=options
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


async def test_default_is_read_only(hass):
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup(hass, controls=None)
        registered = entry_entities(hass, entry)
        assert len(registered) == 23
        assert all(e.domain == "sensor" for e in registered)
        assert not hass.services.has_service(DOMAIN, "alpha3_supervised_mode_test")
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_alpha3_options_require_explicit_controls_opt_in(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=PUMP, data=DATA)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 60, "alpha3_live": True}
    )
    assert result["type"] == "create_entry"
    assert entry.options["alpha3_live"] is True
    assert entry.options["alpha3_controls"] is False


async def test_opt_in_registers_effective_mode_and_ack_button(hass):
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup(hass)
        assert len(entry_entities(hass, entry)) == 28
        selector = entity_id(hass, entry, "control_mode")
        button = entity_id(hass, entry, "acknowledge")
        assert hass.states.get(selector).state == "underfloor_autoadapt"
        assert hass.states.get(button).state == "unavailable"
        assert hass.states.get(selector).attributes["options"] == [
            "constant_pressure",
            "proportional_pressure",
            "constant_curve",
            "radiator_autoadapt",
            "underfloor_autoadapt",
            "combined_autoadapt",
        ]
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert hass.states.get(selector).state == "unavailable"


async def test_select_service_only_publishes_confirmed_mode(hass):
    mode = 14

    async def poll(self):
        return snapshot(mode)

    async def write(*args, **kwargs):
        nonlocal mode
        mode = 15
        kwargs["diagnostic"].update(set_attempted=True, ack_confirmed=True)
        return {"verified_in_session": True}

    with (
        patch(f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data", poll),
        patch(f"{PREFIX}.alpha3_controls.Alpha3Controls._transport", return_value=object()),
        patch(f"{PREFIX}.alpha3_controls.run_mode_step", side_effect=write) as setter,
        patch(
            f"{PREFIX}.alpha3_controls.verify_after_disconnect", AsyncMock(return_value=states(15))
        ),
    ):
        entry = await setup(hass)
        selector = entity_id(hass, entry, "control_mode")
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": selector, "option": "combined_autoadapt"},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert setter.await_count == 1
        assert hass.states.get(selector).state == "combined_autoadapt"
        assert not entry.runtime_data.controls.locked
        assert not entry.runtime_data.paused
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_uncertain_write_lock_survives_reload(hass):
    with (
        patch(
            f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
            AsyncMock(return_value=snapshot()),
        ),
        patch(f"{PREFIX}.alpha3_controls.Alpha3Controls._transport", return_value=object()),
        patch(
            f"{PREFIX}.alpha3_controls.run_mode_step", AsyncMock(side_effect=StateUncertain("test"))
        ) as setter,
    ):
        entry = await setup(hass)
        selector = entity_id(hass, entry, "control_mode")
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                "select",
                "select_option",
                {"entity_id": selector, "option": "combined_autoadapt"},
                blocking=True,
            )
        await hass.async_block_till_done()
        assert entry.runtime_data.controls.locked
        assert hass.states.get(selector).state == "unavailable"
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.runtime_data.controls.locked
        assert setter.await_count == 1
        assert hass.states.get(entity_id(hass, entry, "acknowledge")).state != "unavailable"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unload_cancels_active_control(hass):
    started = asyncio.Event()

    async def blocked(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    with (
        patch(
            f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
            AsyncMock(return_value=snapshot()),
        ),
        patch(f"{PREFIX}.alpha3_controls.Alpha3Controls._transport", return_value=object()),
        patch(f"{PREFIX}.alpha3_controls.run_mode_step", side_effect=blocked),
    ):
        entry = await setup(hass)
        coordinator = entry.runtime_data
        task = asyncio.create_task(
            hass.services.async_call(
                "select",
                "select_option",
                {
                    "entity_id": entity_id(hass, entry, "control_mode"),
                    "option": "combined_autoadapt",
                },
                blocking=True,
            )
        )
        await asyncio.wait_for(started.wait(), 5)
        assert await asyncio.wait_for(hass.config_entries.async_unload(entry.entry_id), 5)
        await hass.async_block_till_done()
        assert coordinator.stopping
        assert coordinator.poll_task is None
        assert coordinator.controls.locked
        assert task.done()
        if not task.cancelled():
            task.exception()


async def test_real_button_acknowledges_lock_without_another_set(hass):
    transport = Mock(connect=AsyncMock(), disconnect=AsyncMock())
    with (
        patch(
            f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
            AsyncMock(return_value=snapshot()),
        ),
        patch(f"{PREFIX}.alpha3_controls.Alpha3Controls._transport", return_value=transport),
        patch(
            f"{PREFIX}.alpha3_controls.run_mode_step", AsyncMock(side_effect=StateUncertain("test"))
        ) as setter,
        patch(f"{PREFIX}.alpha3_modes.verify_identity", AsyncMock()),
        patch(f"{PREFIX}.alpha3_modes.read_states", AsyncMock(return_value=states(14))),
    ):
        entry = await setup(hass)
        selector = entity_id(hass, entry, "control_mode")
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                "select",
                "select_option",
                {"entity_id": selector, "option": "combined_autoadapt"},
                blocking=True,
            )
        await hass.services.async_call(
            "button", "press", {"entity_id": entity_id(hass, entry, "acknowledge")}, blocking=True
        )
        await hass.async_block_till_done()
        assert setter.await_count == 1
        assert not entry.runtime_data.controls.locked
        assert hass.states.get(selector).state == "underfloor_autoadapt"
        transport.disconnect.assert_awaited_once()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_disabling_controls_removes_live_select(hass):
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup(hass)
        selector = entity_id(hass, entry, "control_mode")
        hass.config_entries.async_update_entry(
            entry, options={"alpha3_live": True, "alpha3_controls": False}
        )
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data.controls is None
        assert hass.states.get(selector).state == "unavailable"
        assert await hass.config_entries.async_unload(entry.entry_id)


def probe_results():
    return {
        "energy": {
            "ref": "87/1",
            "outcome": "ok",
            "type": 232,
            "version": 1,
            "size": 26,
            "data_hex": "00",
        },
        "alarms": {"ref": "88/0", "outcome": "object_status", "status": 4, "data_hex": ""},
    }


async def setup_probe(hass, *, controls=None):
    options = {"alpha3_live": True, "alpha3_probe": True}
    if controls is not None:
        options["alpha3_controls"] = controls
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=PUMP, title="Test ALPHA3", data=DATA, options=options
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


async def test_probe_option_is_offered_but_off_by_default(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=PUMP, data=DATA)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 60, "alpha3_live": True}
    )
    assert result["type"] == "create_entry"
    assert entry.options["alpha3_probe"] is False


async def test_probe_button_is_independent_of_write_opt_in(hass):
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup_probe(hass)
        registered = entry_entities(hass, entry)
        assert len(registered) == 24
        assert {e.domain for e in registered} == {"sensor", "button"}
        assert entry.runtime_data.controls is None
        assert hass.states.get(entity_id(hass, entry, "probe")).state != "unavailable"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_probe_and_controls_buttons_coexist(hass):
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup_probe(hass, controls=True)
        assert len(entry_entities(hass, entry)) == 29
        entity_id(hass, entry, "probe")
        entity_id(hass, entry, "acknowledge")
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_probe_press_reads_only_and_stores_results(hass):
    transport = Mock(connect=AsyncMock(), disconnect=AsyncMock())
    with (
        patch(
            f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
            AsyncMock(return_value=snapshot()),
        ),
        patch(f"{PREFIX}.alpha3_prober.Alpha3Prober._transport", return_value=transport),
        patch(f"{PREFIX}.alpha3_prober.verify_identity", AsyncMock()) as identity,
        patch(
            f"{PREFIX}.alpha3_prober.probe_objects", AsyncMock(return_value=probe_results())
        ) as probed,
    ):
        entry = await setup_probe(hass)
        button = entity_id(hass, entry, "probe")
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
        await hass.async_block_till_done()
        identity.assert_awaited_once()
        assert probed.await_count == 1
        transport.disconnect.assert_awaited_once()
        assert not entry.runtime_data.paused
        attributes = hass.states.get(button).attributes
        assert attributes["outcomes"] == {"energy": "ok", "alarms": "object_status"}
        assert attributes["ok"] is False  # synthetic result list is incomplete
        assert "data_hex" not in str(attributes)
        assert entry.runtime_data.prober.results == probe_results()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_probe_failure_is_reported_once_without_retry(hass):
    transport = Mock(connect=AsyncMock(), disconnect=AsyncMock())
    with (
        patch(
            f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
            AsyncMock(return_value=snapshot()),
        ),
        patch(f"{PREFIX}.alpha3_prober.Alpha3Prober._transport", return_value=transport),
        patch(
            f"{PREFIX}.alpha3_prober.verify_identity",
            AsyncMock(side_effect=ValueError("identity or firmware differs")),
        ),
        patch(f"{PREFIX}.alpha3_prober.probe_objects", AsyncMock()) as probed,
    ):
        entry = await setup_probe(hass)
        button = entity_id(hass, entry, "probe")
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
        await hass.async_block_till_done()
        assert probed.await_count == 0
        assert transport.connect.await_count == 1
        transport.disconnect.assert_awaited_once()
        assert not entry.runtime_data.paused
        assert hass.states.get(button).attributes["phase"] == "identity"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_counter_sensors_expose_real_values_and_statistics_classes(hass):
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup(hass, controls=None)
        energy = hass.states.get(entity_id(hass, entry, "energy_kwh"))
        assert float(energy.state) == pytest.approx(44.99931185)
        assert energy.attributes["unit_of_measurement"] == "kWh"
        assert energy.attributes["device_class"] == "energy"
        assert energy.attributes["state_class"] == "total_increasing"
        time_entity = hass.states.get(entity_id(hass, entry, "operating_time_s"))
        assert time_entity.attributes["device_class"] == "duration"
        assert float(time_entity.state) == pytest.approx(7530805 / 3600, rel=1e-3)
        starts = hass.states.get(entity_id(hass, entry, "start_count"))
        assert starts.state == "290"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_counter_sensor_is_unavailable_when_layout_was_refused(hass):
    values = snapshot() | {"energy_kwh": None}
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data", AsyncMock(return_value=values)
    ):
        entry = await setup(hass, controls=None)
        assert hass.states.get(entity_id(hass, entry, "energy_kwh")).state == "unavailable"
        assert hass.states.get(entity_id(hass, entry, "start_count")).state == "290"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_radiator_mode_round_trip_through_the_select_service(hass):
    mode = 14
    steps = []

    async def poll(self):
        return snapshot(mode)

    async def write(*args, **kwargs):
        nonlocal mode
        steps.append(kwargs["step"])
        mode = {"to_radiator": 13, "radiator_to_underfloor": 14}[kwargs["step"]]
        kwargs["diagnostic"].update(set_attempted=True, ack_confirmed=True)
        return {"verified_in_session": True}

    async def reconnect(*args, **kwargs):
        return states(kwargs["mode"])

    with (
        patch(f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data", poll),
        patch(f"{PREFIX}.alpha3_controls.Alpha3Controls._transport", return_value=object()),
        patch(f"{PREFIX}.alpha3_controls.run_mode_step", side_effect=write),
        patch(f"{PREFIX}.alpha3_controls.verify_after_disconnect", side_effect=reconnect),
    ):
        entry = await setup(hass)
        selector = entity_id(hass, entry, "control_mode")
        for option in ("radiator_autoadapt", "underfloor_autoadapt"):
            await hass.services.async_call(
                "select", "select_option", {"entity_id": selector, "option": option}, blocking=True
            )
            await hass.async_block_till_done()
            assert hass.states.get(selector).state == option
        assert steps == ["to_radiator", "radiator_to_underfloor"]
        assert not entry.runtime_data.controls.locked
        # 13 -> 15 directly is not offered as a verified change.
        mode = 13
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                "select",
                "select_option",
                {"entity_id": selector, "option": "combined_autoadapt"},
                blocking=True,
            )
        assert steps == ["to_radiator", "radiator_to_underfloor"]
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_setpoint_number_shows_pump_limits_and_hides_when_locked(hass):
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup(hass)
        number = entity_id(hass, entry, "cp_setpoint")
        state = hass.states.get(number)
        assert float(state.state) == pytest.approx(30000.0 / 9804.0, abs=1e-3)
        assert state.attributes["min"] == pytest.approx(1.5, abs=0.01)
        assert state.attributes["max"] == pytest.approx(4.5, abs=0.01)
        assert state.attributes["unit_of_measurement"] == "m"
        assert state.attributes["setpoint_pa"] == 30000.0
        assert state.attributes["active"] is False
        entry.runtime_data.controls.locked = True
        entry.runtime_data.async_update_listeners()
        await hass.async_block_till_done()
        assert hass.states.get(number).state == "unavailable"
        entry.runtime_data.controls.locked = False
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_number_service_writes_once_logs_and_shows_the_read_back(hass):
    cp_after = {
        "86/15": {
            "cp_limit_default_pa": 29412.0,
            "cp_limit_min_pa": 14706.0,
            "cp_limit_max_pa": 44118.0,
            "payload_hex": "00",
        },
        "86/16": {"cp_setpoint_pa": 2.6 * 9804.0, "payload_hex": "abcd"},
    }

    async def write(*args, **kwargs):
        kwargs["diagnostic"].update(set_attempted=True, ack_confirmed=True, ack_status=0)
        return {"mode": 14, "expected_payload_hex": "abcd"}

    with (
        patch(
            f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
            AsyncMock(return_value=snapshot()),
        ),
        patch(f"{PREFIX}.alpha3_controls.Alpha3Controls._transport", return_value=object()),
        patch(f"{PREFIX}.alpha3_controls.run_setpoint_step", side_effect=write) as setter,
        patch(
            f"{PREFIX}.alpha3_controls.verify_setpoint_after_disconnect",
            AsyncMock(return_value={"states": states(14), "cp": cp_after}),
        ),
    ):
        entry = await setup(hass)
        number = entity_id(hass, entry, "cp_setpoint")
        log_sensor = entity_id(hass, entry, "last_operation")
        assert hass.states.get(log_sensor).state == "unavailable"  # nothing logged yet
        await hass.services.async_call(
            "number", "set_value", {"entity_id": number, "value": 2.6}, blocking=True
        )
        await hass.async_block_till_done()
        assert setter.await_count == 1
        assert setter.await_args.kwargs["new_pa"] == pytest.approx(2.6 * 9804.0)
        assert not entry.runtime_data.controls.locked
        entry_log = entry.runtime_data.controls.last_entry
        assert entry_log["kind"] == "setpoint"
        assert entry_log["success"] is True
        assert entry_log["old_cp_setpoint_pa"] == 30000.0
        assert entry_log["new_cp_setpoint_pa"] == pytest.approx(2.6 * 9804.0)
        logged = hass.states.get(log_sensor)
        assert logged.state != "unavailable"
        assert logged.attributes["kind"] == "setpoint"
        assert logged.attributes["success"] is True
        assert logged.attributes["control_locked"] is False
        assert "states_before" not in logged.attributes
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_constant_pressure_switch_is_guarded_in_real_ha(hass):
    high = snapshot() | {"cp_setpoint_pa": 44117.6}
    with (
        patch(
            f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
            AsyncMock(return_value=high),
        ),
        patch(f"{PREFIX}.alpha3_controls.run_mode_step") as setter,
    ):
        entry = await setup(hass)
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                "select",
                "select_option",
                {
                    "entity_id": entity_id(hass, entry, "control_mode"),
                    "option": "constant_pressure",
                },
                blocking=True,
            )
        assert setter.call_count == 0
        assert not entry.runtime_data.controls.locked
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_fault_sensors_show_counts_and_raw_codes(hass):
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup(hass, controls=None)
        alarms = hass.states.get(entity_id(hass, entry, "alarm_count"))
        assert alarms.state == "0"
        assert alarms.attributes["codes"] == []
        warnings = hass.states.get(entity_id(hass, entry, "warning_count"))
        assert warnings.state == "1"
        assert warnings.attributes["codes"] == [7]
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_extra_statistics_are_registered_but_disabled_by_default(hass):
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup(hass, controls=None)
        registry = er.async_get(hass)
        for key in (
            "starts_last_hour",
            "starts_last_24h",
            "running_time_24h_s",
            "last_cycle_s",
            "power_ups",
            "power_on_time_s",
        ):
            reg = registry.async_get(entity_id(hass, entry, key))
            assert reg.disabled_by is not None
            assert hass.states.get(reg.entity_id) is None
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_external_change_is_logged_fires_an_event_and_updates_the_sensor(hass):
    events = []
    hass.bus.async_listen("grundfos_ble_external_change", lambda event: events.append(event.data))
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup(hass)
        controls = entry.runtime_data.controls
        await controls.async_observe(snapshot(14))
        await controls.async_observe(snapshot(15))
        entry.runtime_data.async_update_listeners()
        await hass.async_block_till_done()
        assert len(events) == 1
        assert events[0]["changes"]["control_mode_code"] == [14, 15]
        assert controls.last_entry["kind"] == "external"
        logged = hass.states.get(entity_id(hass, entry, "last_operation"))
        assert logged.state != "unavailable"
        assert logged.attributes["kind"] == "external"
        assert logged.attributes["changes"]["control_mode_code"] == [14, 15]
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_night_setback_sensor_shows_the_pump_status(hass):
    with patch(
        f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data",
        AsyncMock(return_value=snapshot()),
    ):
        entry = await setup(hass, controls=None)
        night = hass.states.get(entity_id(hass, entry, "autonight"))
        assert night.state == "off"
        assert night.attributes["options"] == ["off", "on"]
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_night_setback_switch_writes_once_and_shows_the_read_back(hass):
    pump = {"autonight": "off"}

    async def poll(self):
        return snapshot() | {"autonight": pump["autonight"]}

    async def write(*args, **kwargs):
        pump["autonight"] = "on"
        kwargs["diagnostic"].update(set_attempted=True, ack_confirmed=True, ack_status=0)
        return {"mode": 14, "old": "off", "new": "on"}

    with (
        patch(f"{PREFIX}.alpha3_live.Alpha3Coordinator._async_update_data", poll),
        patch(f"{PREFIX}.alpha3_controls.Alpha3Controls._transport", return_value=object()),
        patch(f"{PREFIX}.alpha3_controls.run_autonight_step", side_effect=write) as setter,
        patch(
            f"{PREFIX}.alpha3_controls.verify_autonight_after_disconnect",
            AsyncMock(return_value={"states": states(14), "autonight": "on"}),
        ),
    ):
        entry = await setup(hass)
        switch = entity_id(hass, entry, "night_setback")
        assert hass.states.get(switch).state == "off"
        await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
        await hass.async_block_till_done()
        assert setter.await_count == 1
        assert setter.await_args.kwargs["enabled"] is True
        assert hass.states.get(switch).state == "on"
        log = entry.runtime_data.controls.last_entry
        assert log["kind"] == "autonight"
        assert log["old_autonight"] == "off"
        assert log["success"] is True
        assert not entry.runtime_data.controls.locked
        assert await hass.config_entries.async_unload(entry.entry_id)
