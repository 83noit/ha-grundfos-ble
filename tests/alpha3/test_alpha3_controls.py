"""Actual controller code with HA storage/coordinator API doubles; no Bluetooth."""

import ast
import asyncio
from contextlib import asynccontextmanager
import json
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


def load_controller(store):
    tree = ast.parse((COMPONENT / "alpha3_controls.py").read_text())
    tree.body = strip_imports(tree.body)
    namespace = {
        "asyncio": asyncio,
        "asynccontextmanager": asynccontextmanager,
        "Store": lambda *args: store,
        "HomeAssistantError": RuntimeError,
        "BleTransport": Mock(),
        "bluetooth": NS(),
        "CONFIRMATION": write.CONFIRMATION,
        "STEPS": write.STEPS,
        "check_states": write.check_states,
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


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = Store()
        self.ns = load_controller(self.store)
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
        hass = NS(config_entries=NS(flow=NS(async_progress_by_handler=lambda domain: [])))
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


if __name__ == "__main__":
    unittest.main()
