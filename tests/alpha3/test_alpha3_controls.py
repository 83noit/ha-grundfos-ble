"""Actual controller code with HA storage/coordinator API doubles; no Bluetooth."""

import ast
import asyncio
from contextlib import asynccontextmanager
import json
import logging
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from ._loader import COMPONENT, run_tree, strip_imports
from .test_alpha3_modes import WriteReplay, write


class Store:
    def __init__(self, *args):
        self.saved = None
        self.fail_save = False

    async def async_load(self):
        return self.saved

    async def async_save(self, data):
        if self.fail_save:
            raise OSError("synthetic storage failure")
        self.saved = dict(data)


def load_controller(store, log_store=None):
    tree = ast.parse((COMPONENT / "alpha3_controls.py").read_text())
    tree.body = strip_imports(tree.body)
    namespace = {
        "asyncio": asyncio,
        "asynccontextmanager": asynccontextmanager,
        "Store": lambda hass, version, key: log_store if "alpha3_log" in key else store,
        "logging": logging,
        "UTC": __import__("datetime").UTC,
        "datetime": __import__("datetime").datetime,
        "PA_PER_M": 9804.0,
        "SETPOINT_MODES": (14, 0),
        "flat_cp": lambda cp: cp,
        "run_setpoint_step": AsyncMock(),
        "run_autonight_step": AsyncMock(),
        "verify_autonight_after_disconnect": AsyncMock(),
        "verify_setpoint_after_disconnect": AsyncMock(),
        "HomeAssistantError": RuntimeError,
        "BleTransport": Mock(),
        "bluetooth": NS(),
        "CONFIRMATION": write.CONFIRMATION,
        "STEPS": write.STEPS,
        "check_states": write.check_states,
        "slot_pressure": write.slot_pressure,
        "run_mode_step": AsyncMock(),
        "verify_after_disconnect": AsyncMock(),
        "__package__": "custom_components.grundfos_ble",
    }
    run_tree(tree, "actual_alpha3_controls", namespace)
    return namespace


def states(mode):
    replay = WriteReplay(mode=mode)
    return {
        str(ref): write.decode_state_frame(ref, replay.responses[i])
        for i, ref in enumerate(write.STATE_REFS)
    }


class ControlCase(unittest.IsolatedAsyncioTestCase):
    """Controller wired to storage and coordinator doubles."""

    async def asyncSetUp(self):
        self.store = Store()
        self.log_store = Store()
        self.ns = load_controller(self.store, self.log_store)
        self.coordinator = NS(
            address="pump",
            source="NUC",
            paused=False,
            stopping=False,
            poll_task=None,
            data={"control_mode_code": 14},
            last_update_success=True,
            async_wait_idle=AsyncMock(),
            async_request_refresh=AsyncMock(),
            async_update_listeners=Mock(),
        )
        self.coordinator.pause_polling = lambda: setattr(self.coordinator, "paused", True)
        self.coordinator.resume_polling = lambda: setattr(self.coordinator, "paused", False)
        self.coordinator.async_set_updated_data = lambda data: setattr(
            self.coordinator, "data", data
        )
        self.events = []
        hass = NS(
            config_entries=NS(flow=NS(async_progress_by_handler=lambda domain: [])),
            bus=NS(async_fire=lambda name, data: self.events.append((name, data))),
        )
        self.controller = self.ns["Alpha3Controls"](hass, NS(entry_id="entry"), self.coordinator)
        self.controller._transport = Mock(return_value=NS())
        await self.controller.async_initialize()
        self.ns["verify_after_disconnect"].return_value = states(15)

        async def change(*args, **kwargs):
            self.assertEqual(self.store.saved, {"locked": True})
            self.assertTrue(self.coordinator.paused)
            kwargs["diagnostic"].update(set_attempted=True, ack_confirmed=True)
            return {"verified_in_session": True}

        self.ns["run_mode_step"].side_effect = change


class ControlTests(ControlCase):
    async def test_successful_select_is_confirmed_then_unlocked(self):
        await self.controller.async_select("combined_autoadapt")
        self.assertEqual(self.coordinator.data["control_mode_code"], 15)
        self.assertNotIn("power_w", self.coordinator.data)
        self.assertFalse(self.controller.locked)
        self.assertEqual(self.store.saved, {"locked": False})
        self.assertTrue(self.controller.report["success"])
        self.coordinator.async_request_refresh.assert_awaited_once()
        self.assertFalse(self.coordinator.paused)
        self.assertIsNone(self.coordinator.poll_task)

    async def test_uncertain_write_stays_locked_across_reinitialization(self):
        self.ns["verify_after_disconnect"].side_effect = TimeoutError
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("combined_autoadapt")
        self.assertTrue(self.controller.locked)
        self.assertEqual(self.coordinator.data["control_mode_code"], 14)
        self.assertFalse(self.controller.report["success"])
        # A new controller loads the same persistent lock without resending.
        await self.controller.async_initialize()
        self.assertTrue(self.controller.locked)
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("combined_autoadapt")
        self.assertEqual(self.ns["run_mode_step"].await_count, 1)

    async def test_failed_storage_prevents_any_set(self):
        self.store.fail_save = True
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("combined_autoadapt")
        self.ns["run_mode_step"].assert_not_awaited()
        self.assertTrue(self.controller.locked)
        self.assertFalse(self.coordinator.paused)

    async def test_failed_unlock_storage_stays_locked(self):
        async def verify(*args, **kwargs):
            self.store.fail_save = True
            return states(15)

        self.ns["verify_after_disconnect"].side_effect = verify
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("combined_autoadapt")
        self.assertTrue(self.controller.locked)
        self.assertEqual(self.store.saved, {"locked": True})

    async def test_same_option_reads_instead_of_echoing_set(self):
        await self.controller.async_select("underfloor_autoadapt")
        self.ns["run_mode_step"].assert_not_awaited()
        self.coordinator.async_request_refresh.assert_awaited_once()

    async def test_invalid_or_unavailable_state_never_sets(self):
        for option in ("stop", "constant_pressure"):
            with self.assertRaises(RuntimeError):
                await self.controller.async_select(option)
        self.coordinator.last_update_success = False
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("combined_autoadapt")
        self.ns["run_mode_step"].assert_not_awaited()

    async def test_reverse_uses_existing_tested_reverse_path(self):
        self.coordinator.data["control_mode_code"] = 15
        self.ns["verify_after_disconnect"].return_value = states(14)
        await self.controller.async_select("underfloor_autoadapt")
        self.assertEqual(self.ns["run_mode_step"].await_args.kwargs["step"], "restore_underfloor")

    async def test_radiator_mode_uses_its_own_steps_both_ways(self):
        self.ns["verify_after_disconnect"].return_value = states(13)
        await self.controller.async_select("radiator_autoadapt")
        self.assertEqual(self.ns["run_mode_step"].await_args.kwargs["step"], "to_radiator")
        self.assertEqual(self.coordinator.data["control_mode_code"], 13)
        self.ns["verify_after_disconnect"].return_value = states(14)
        await self.controller.async_select("underfloor_autoadapt")
        self.assertEqual(
            self.ns["run_mode_step"].await_args.kwargs["step"],
            "radiator_to_underfloor",
        )
        self.assertFalse(self.controller.locked)

    async def test_direct_13_15_changes_are_refused_without_lock_or_set(self):
        for current, option in ((13, "combined_autoadapt"), (15, "radiator_autoadapt")):
            self.coordinator.data["control_mode_code"] = current
            with self.assertRaises(RuntimeError):
                await self.controller.async_select(option)
        self.ns["run_mode_step"].assert_not_awaited()
        self.assertFalse(self.controller.locked)
        self.assertIsNone(self.store.saved)

    async def test_busy_rejects_parallel_set(self):
        started = asyncio.Event()
        finish = asyncio.Event()

        async def blocked(*args, **kwargs):
            started.set()
            await finish.wait()
            return {}

        self.ns["run_mode_step"].side_effect = blocked
        first = asyncio.create_task(self.controller.async_select("combined_autoadapt"))
        await started.wait()
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("combined_autoadapt")
        finish.set()
        await first
        self.assertEqual(self.ns["run_mode_step"].await_count, 1)

    async def test_cancel_keeps_persistent_lock_and_resumes(self):
        self.ns["run_mode_step"].side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.controller.async_select("combined_autoadapt")
        self.assertTrue(self.controller.locked)
        self.assertEqual(self.store.saved, {"locked": True})
        self.assertFalse(self.coordinator.paused)
        self.assertIsNone(self.coordinator.poll_task)

    async def test_bad_stored_lock_fails_closed(self):
        self.store.saved = {}
        await self.controller.async_initialize()
        self.assertTrue(self.controller.locked)
        self.store.saved = "invalid"
        with self.assertRaises(RuntimeError):
            await self.controller.async_initialize()

    async def test_report_contains_no_nonserializable_values(self):
        await self.controller.async_select("combined_autoadapt")
        json.dumps(self.controller.report)

    async def test_explicit_acknowledgement_is_read_only(self):
        await self.controller._save(True)
        transport = NS(connect=AsyncMock(), disconnect=AsyncMock())
        self.controller._transport.return_value = transport
        with (
            patch.object(write, "verify_identity", AsyncMock()),
            patch.object(write, "read_states", AsyncMock(return_value=states(14))),
        ):
            await self.controller.async_acknowledge()
        self.assertFalse(self.controller.locked)
        self.assertEqual(self.store.saved, {"locked": False})
        self.ns["run_mode_step"].assert_not_awaited()
        transport.disconnect.assert_awaited_once()

    async def test_wrong_source_acknowledgement_keeps_lock(self):
        await self.controller._save(True)
        transport = NS(connect=AsyncMock(), disconnect=AsyncMock())
        self.controller._transport.return_value = transport
        raw = states(14)
        raw["86/8"]["payload_hex"] = "02" + raw["86/8"]["payload_hex"][2:]
        with (
            patch.object(write, "verify_identity", AsyncMock()),
            patch.object(write, "read_states", AsyncMock(return_value=raw)),
        ):
            with self.assertRaises(RuntimeError):
                await self.controller.async_acknowledge()
        self.assertTrue(self.controller.locked)
        self.ns["run_mode_step"].assert_not_awaited()
        transport.disconnect.assert_awaited_once()


class SetpointTests(ControlCase):
    """Setpoint writes, constant-pressure switching guard and the persistent log."""

    DATA = {  # noqa: RUF012 - read-only test fixture
        "control_mode_code": 14,
        "effective_setpoint_pa": 28800.0,
        "cp_setpoint_pa": 30000.0,
        "cp_limit_min_pa": 14706.0,
        "cp_limit_max_pa": 44118.0,
        "cp_limit_default_pa": 29412.0,
        "states": states(14),
    }

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.coordinator.data = dict(self.DATA)

        async def write(*args, **kwargs):
            self.assertEqual(self.store.saved, {"locked": True})
            self.assertTrue(self.coordinator.paused)
            # The log entry is persisted before anything is sent.
            self.assertEqual(self.log_store.saved["entries"][-1]["kind"], "setpoint")
            self.assertIsNone(self.log_store.saved["entries"][-1].get("success"))
            kwargs["diagnostic"].update(set_attempted=True, ack_confirmed=True, ack_status=0)
            return {"mode": 14, "expected_payload_hex": "abcd"}

        self.ns["run_setpoint_step"].side_effect = write
        self.ns["verify_setpoint_after_disconnect"].return_value = {
            "states": states(14),
            "cp": {"86/16": {"payload_hex": "abcd"}},
        }

    async def test_setpoint_is_logged_with_baseline_then_unlocked(self):
        await self.controller.async_set_setpoint(2.9)
        kwargs = self.ns["run_setpoint_step"].await_args.kwargs
        self.assertAlmostEqual(kwargs["new_pa"], 2.9 * 9804.0)
        self.assertFalse(self.controller.locked)
        entry = self.log_store.saved["entries"][-1]
        self.assertTrue(entry["success"])
        self.assertEqual(entry["kind"], "setpoint")
        self.assertEqual(entry["old_cp_setpoint_pa"], 30000.0)
        self.assertAlmostEqual(entry["new_cp_setpoint_pa"], 2.9 * 9804.0)
        self.assertEqual(entry["old_mode"], 14)
        self.assertEqual(
            entry["states_before"], {k: v["payload_hex"] for k, v in states(14).items()}
        )
        self.assertIn("states_after", entry)
        self.assertIn("time_start", entry)
        self.assertIn("time_end", entry)
        self.assertEqual(self.controller.last_entry, entry)
        json.dumps(self.log_store.saved)  # fully serialisable
        self.coordinator.async_request_refresh.assert_awaited_once()

    async def test_refusals_never_lock_log_or_send(self):
        cases = {
            "above limit": (dict(self.DATA), 4.6),
            "below limit": (dict(self.DATA), 1.4),
            "mode 15": (self.DATA | {"control_mode_code": 15}, 2.9),
            "limits unknown": (self.DATA | {"cp_limit_min_pa": None}, 2.9),
        }
        for name, (data, value) in cases.items():
            with self.subTest(name), self.assertRaises(RuntimeError):
                self.coordinator.data = data
                await self.controller.async_set_setpoint(value)
        self.coordinator.last_update_success = False
        with self.assertRaises(RuntimeError):
            await self.controller.async_set_setpoint(2.9)
        self.ns["run_setpoint_step"].assert_not_awaited()
        self.assertFalse(self.controller.locked)
        self.assertEqual(self.controller.log, [])

    async def test_same_value_only_refreshes(self):
        await self.controller.async_set_setpoint(30000.0 / 9804.0)
        self.ns["run_setpoint_step"].assert_not_awaited()
        self.coordinator.async_request_refresh.assert_awaited_once()
        self.assertEqual(self.controller.log, [])

    async def test_failure_is_logged_stays_locked_and_is_not_retried(self):
        self.ns["verify_setpoint_after_disconnect"].side_effect = TimeoutError
        with self.assertRaises(RuntimeError):
            await self.controller.async_set_setpoint(2.9)
        self.assertTrue(self.controller.locked)
        entry = self.log_store.saved["entries"][-1]
        self.assertFalse(entry["success"])
        self.assertEqual(entry["error_type"], "TimeoutError")
        self.assertEqual(entry["phase"], "prepare_reconnect")
        self.assertEqual(entry["ack_status"], 0)
        self.assertEqual(self.ns["run_setpoint_step"].await_count, 1)
        with self.assertRaises(RuntimeError):
            await self.controller.async_set_setpoint(2.8)
        self.assertEqual(self.ns["run_setpoint_step"].await_count, 1)

    async def test_log_failure_before_the_set_prevents_the_set(self):
        self.log_store.fail_save = True
        with self.assertRaises(RuntimeError):
            await self.controller.async_set_setpoint(2.9)
        self.ns["run_setpoint_step"].assert_not_awaited()
        self.assertTrue(self.controller.locked)

    async def test_log_is_loaded_after_restart_and_capped(self):
        await self.controller.async_set_setpoint(2.9)
        controller = self.ns["Alpha3Controls"](
            NS(config_entries=NS(flow=NS(async_progress_by_handler=lambda d: []))),
            NS(entry_id="entry"),
            self.coordinator,
        )
        await controller.async_initialize()
        self.assertEqual(len(controller.log), 1)
        controller.log = [{"i": i} for i in range(250)]
        await controller._log_begin({"kind": "mode"})
        self.assertEqual(len(controller.log), 200)

    async def test_mode_change_is_logged_too(self):
        await self.controller.async_select("combined_autoadapt")
        entry = self.log_store.saved["entries"][-1]
        self.assertEqual(
            (entry["kind"], entry["step"], entry["old_mode"], entry["new_mode"], entry["success"]),
            ("mode", "to_combined", 14, 15, True),
        )

    async def test_constant_pressure_needs_an_explicit_setpoint_not_above_the_head(self):
        self.coordinator.data = self.DATA | {"cp_setpoint_pa": 44117.6}  # the pump's maximum
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("constant_pressure")
        self.coordinator.data = self.DATA | {"cp_setpoint_pa": None}
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("constant_pressure")
        self.ns["run_mode_step"].assert_not_awaited()
        self.assertFalse(self.controller.locked)
        self.assertEqual(self.controller.log, [])
        self.ns["verify_after_disconnect"].return_value = states(0)
        self.coordinator.data = self.DATA | {"cp_setpoint_pa": 28431.6}
        await self.controller.async_select("constant_pressure")
        self.assertEqual(self.ns["run_mode_step"].await_args.kwargs["step"], "to_constant_pressure")
        self.assertEqual(self.coordinator.data["control_mode_code"], 0)

    async def test_constant_pressure_only_exchanges_with_underfloor(self):
        self.coordinator.data = self.DATA | {"control_mode_code": 0}
        self.ns["verify_after_disconnect"].return_value = states(14)
        await self.controller.async_select("underfloor_autoadapt")
        self.assertEqual(
            self.ns["run_mode_step"].await_args.kwargs["step"],
            "constant_pressure_to_underfloor",
        )
        for current, option in (
            (0, "radiator_autoadapt"),
            (13, "constant_pressure"),
            (15, "constant_pressure"),
        ):
            self.coordinator.data = self.DATA | {"control_mode_code": current}
            with self.assertRaises(RuntimeError):
                await self.controller.async_select(option)
        self.assertEqual(self.ns["run_mode_step"].await_count, 1)


class NewModeTests(ControlCase):
    """Proportional pressure and the constant curve are reachable only from modes 0 and 14."""

    async def test_steps_from_constant_pressure_and_back(self):
        for option, target, out_step, back_step in (
            ("proportional_pressure", 1, "to_proportional_from_cp", "proportional_to_cp"),
            ("constant_curve", 2, "to_constant_curve_from_cp", "constant_curve_to_cp"),
        ):
            with self.subTest(option=option):
                self.coordinator.data = {
                    "control_mode_code": 0,
                    "states": states(0),
                    "cp_setpoint_pa": 14706.0,
                    "effective_setpoint_pa": 14706.0,
                }
                self.ns["verify_after_disconnect"].return_value = states(target)
                await self.controller.async_select(option)
                self.assertEqual(self.ns["run_mode_step"].await_args.kwargs["step"], out_step)
                self.assertEqual(self.coordinator.data["control_mode_code"], target)
                # In the other mode the setpoint slot shows that mode's setpoint (higher here).
                self.coordinator.data["effective_setpoint_pa"] = 29412.0
                self.ns["verify_after_disconnect"].return_value = states(0)
                await self.controller.async_select("constant_pressure")
                self.assertEqual(self.ns["run_mode_step"].await_args.kwargs["step"], back_step)
                self.assertFalse(self.controller.locked)

    async def test_other_pairs_are_refused_without_lock_or_set(self):
        for current, option in (
            (1, "constant_curve"),
            (2, "proportional_pressure"),
            (13, "proportional_pressure"),
            (15, "constant_curve"),
        ):
            self.coordinator.data = {"control_mode_code": current, "states": states(14)}
            with self.assertRaises(RuntimeError):
                await self.controller.async_select(option)
        self.ns["run_mode_step"].assert_not_awaited()
        self.assertFalse(self.controller.locked)


class ConstantCurveReturnTests(ControlCase):
    """The slot of the constant curve is rpm, so the step-up guard must not compare it."""

    BASE = {  # noqa: RUF012 - read-only test fixture
        "control_mode_code": 2,
        "states": states(2),
        "cp_setpoint_pa": 18627.45,
        "effective_setpoint_pa": None,
    }

    async def test_return_from_the_constant_curve_uses_the_estimated_head(self):
        self.ns["verify_after_disconnect"].return_value = states(0)
        self.coordinator.data = self.BASE | {"head_m": 3.0}
        await self.controller.async_select("constant_pressure")
        self.assertEqual(self.ns["run_mode_step"].await_args.kwargs["step"], "constant_curve_to_cp")

    async def test_return_is_refused_when_the_stored_value_is_far_above_the_head(self):
        self.coordinator.data = self.BASE | {"head_m": 1.0, "cp_setpoint_pa": 40000.0}
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("constant_pressure")
        self.ns["run_mode_step"].assert_not_awaited()
        self.assertFalse(self.controller.locked)

    async def test_return_without_any_comparable_head_is_allowed(self):
        self.ns["verify_after_disconnect"].return_value = states(0)
        self.coordinator.data = dict(self.BASE)
        await self.controller.async_select("constant_pressure")
        self.ns["run_mode_step"].assert_awaited_once()

    async def test_other_modes_still_need_a_comparable_head(self):
        self.coordinator.data = self.BASE | {
            "control_mode_code": 14,
            "effective_setpoint_pa": None,
        }
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("constant_pressure")


class NightSetbackTests(ControlCase):
    DATA = {  # noqa: RUF012 - read-only test fixture
        "control_mode_code": 14,
        "states": states(14),
        "autonight": "off",
        "cp_setpoint_pa": 18627.45,
    }

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.coordinator.data = dict(self.DATA)

        async def write(*args, **kwargs):
            self.assertEqual(self.store.saved, {"locked": True})
            self.assertEqual(self.log_store.saved["entries"][-1]["kind"], "autonight")
            kwargs["diagnostic"].update(set_attempted=True, ack_confirmed=True, ack_status=0)
            return {"mode": 14, "old": "off", "new": "on"}

        self.ns["run_autonight_step"].side_effect = write
        self.ns["verify_autonight_after_disconnect"].return_value = {
            "states": states(14),
            "autonight": "on",
        }

    async def test_switching_on_is_logged_with_the_old_value_then_unlocked(self):
        await self.controller.async_set_autonight(True)
        self.assertTrue(self.ns["run_autonight_step"].await_args.kwargs["enabled"])
        entry = self.log_store.saved["entries"][-1]
        self.assertEqual(
            (entry["kind"], entry["old_autonight"], entry["new_autonight"], entry["success"]),
            ("autonight", "off", "on", True),
        )
        self.assertFalse(self.controller.locked)
        self.assertEqual(self.coordinator.data["autonight"], "on")
        self.assertEqual(self.coordinator.data["control_mode_code"], 14)
        json.dumps(self.log_store.saved)

    async def test_own_change_is_not_reported_as_external(self):
        await self.controller.async_observe(self.DATA | {"operation_mode_code": 0})
        await self.controller.async_set_autonight(True)
        await self.controller.async_observe(
            self.DATA | {"operation_mode_code": 0, "autonight": "on"}
        )
        self.assertEqual([e["kind"] for e in self.controller.log], ["autonight"])

    async def test_a_change_made_in_the_app_is_logged_as_external(self):
        await self.controller.async_observe(dict(self.DATA))
        await self.controller.async_observe(self.DATA | {"autonight": "on"})
        self.assertEqual(self.controller.last_entry["kind"], "external")
        self.assertEqual(self.controller.last_entry["changes"]["autonight"], ["off", "on"])

    async def test_refusals_never_lock_log_or_send(self):
        cases = {
            "unknown status": self.DATA | {"autonight": None},
            "unknown mode": self.DATA | {"control_mode_code": 99},
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(RuntimeError):
                self.coordinator.data = data
                await self.controller.async_set_autonight(True)
        self.coordinator.data = dict(self.DATA)
        self.controller.locked = True
        with self.assertRaises(RuntimeError):
            await self.controller.async_set_autonight(True)
        self.controller.locked = False
        self.coordinator.last_update_success = False
        with self.assertRaises(RuntimeError):
            await self.controller.async_set_autonight(True)
        self.ns["run_autonight_step"].assert_not_awaited()
        self.assertEqual(self.controller.log, [])

    async def test_same_value_only_refreshes(self):
        await self.controller.async_set_autonight(False)
        self.ns["run_autonight_step"].assert_not_awaited()
        self.coordinator.async_request_refresh.assert_awaited_once()

    async def test_failure_is_logged_stays_locked_and_is_not_retried(self):
        self.ns["verify_autonight_after_disconnect"].side_effect = TimeoutError
        with self.assertRaises(RuntimeError):
            await self.controller.async_set_autonight(True)
        self.assertTrue(self.controller.locked)
        entry = self.log_store.saved["entries"][-1]
        self.assertFalse(entry["success"])
        self.assertEqual(entry["phase"], "prepare_reconnect")
        with self.assertRaises(RuntimeError):
            await self.controller.async_set_autonight(True)
        self.assertEqual(self.ns["run_autonight_step"].await_count, 1)


class ObserveTests(ControlCase):
    """External changes are logged; own changes and unclear states only set the baseline."""

    BASE = {  # noqa: RUF012 - read-only test fixture
        "control_mode_code": 14,
        "operation_mode_code": 0,
        "control_source_code": 1,
        "cp_setpoint_pa": 19607.84,
    }

    async def test_first_poll_only_sets_the_baseline(self):
        await self.controller.async_observe(dict(self.BASE))
        self.assertEqual(self.controller.log, [])
        self.assertEqual(self.log_store.saved["seen"]["control_mode_code"], 14)
        self.assertEqual(self.events, [])

    async def test_mode_or_setpoint_change_is_logged_with_a_window_and_an_event(self):
        await self.controller.async_observe(dict(self.BASE))
        first = self.controller.seen["time"]
        await self.controller.async_observe(dict(self.BASE))  # unchanged
        self.assertEqual(self.controller.log, [])
        await self.controller.async_observe(
            self.BASE | {"control_mode_code": 0, "cp_setpoint_pa": 28431.6}
        )
        entry = self.controller.last_entry
        self.assertEqual(entry["kind"], "external")
        self.assertEqual(entry["changes"]["control_mode_code"], [14, 0])
        self.assertEqual(entry["changes"]["cp_setpoint_pa"], [19607.84, 28431.6])
        self.assertNotIn("operation_mode_code", entry["changes"])
        self.assertIn("time_start", entry)
        self.assertEqual(entry["time_start"], self.controller.seen["time"] or first)
        self.assertEqual(self.events[-1][0], "grundfos_ble_external_change")
        self.assertEqual(self.events[-1][1]["changes"], entry["changes"])
        self.assertEqual(self.log_store.saved["entries"][-1]["kind"], "external")
        json.dumps(self.log_store.saved)
        # The new state is the baseline: no repeated entry.
        await self.controller.async_observe(
            self.BASE | {"control_mode_code": 0, "cp_setpoint_pa": 28431.6}
        )
        self.assertEqual(len(self.controller.log), 1)

    async def test_noise_missing_values_and_busy_polls_are_ignored(self):
        await self.controller.async_observe(dict(self.BASE))
        await self.controller.async_observe(self.BASE | {"cp_setpoint_pa": 19607.84 + 0.3})
        await self.controller.async_observe(self.BASE | {"cp_setpoint_pa": None})
        self.controller.busy = True
        await self.controller.async_observe(self.BASE | {"control_mode_code": 15})
        self.controller.busy = False
        self.assertEqual(self.controller.log, [])
        # A missing value keeps the previous baseline instead of resetting it.
        self.assertAlmostEqual(self.controller.seen["cp_setpoint_pa"], 19607.84 + 0.3)

    async def test_own_operation_is_not_external_and_failure_rebaselines(self):
        self.coordinator.data = {"control_mode_code": 14, "states": states(14)}
        await self.controller.async_observe(dict(self.BASE))
        self.ns["verify_after_disconnect"].return_value = states(15)
        await self.controller.async_select("combined_autoadapt")
        await self.controller.async_observe(self.BASE | {"control_mode_code": 15})
        self.assertEqual([e["kind"] for e in self.controller.log], ["mode"])
        # An unclear result clears the baseline; the next poll adds no external entry.
        self.ns["verify_after_disconnect"].side_effect = TimeoutError
        self.coordinator.data = {"control_mode_code": 15, "states": states(15)}
        with self.assertRaises(RuntimeError):
            await self.controller.async_select("underfloor_autoadapt")
        self.assertIsNone(self.controller.seen)
        await self.controller.async_observe(self.BASE | {"control_mode_code": 15})
        self.assertEqual([e["kind"] for e in self.controller.log], ["mode", "mode"])

    async def test_a_change_while_home_assistant_was_down_is_found_after_restart(self):
        await self.controller.async_observe(dict(self.BASE))
        hass = NS(
            config_entries=NS(flow=NS(async_progress_by_handler=lambda d: [])),
            bus=NS(async_fire=lambda name, data: self.events.append((name, data))),
        )
        again = self.ns["Alpha3Controls"](hass, NS(entry_id="entry"), self.coordinator)
        await again.async_initialize()
        await again.async_observe(self.BASE | {"control_mode_code": 13})
        self.assertEqual(again.last_entry["changes"]["control_mode_code"], [14, 13])

    async def test_storage_failure_never_raises(self):
        await self.controller.async_observe(dict(self.BASE))
        self.log_store.fail_save = True
        await self.controller.async_observe(self.BASE | {"control_mode_code": 15})
        await self.controller.async_observe({})


if __name__ == "__main__":
    unittest.main()
