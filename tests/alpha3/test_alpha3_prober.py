"""Actual prober code with HA storage/coordinator API doubles; no Bluetooth."""

import ast
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

from custom_components.grundfos_ble import alpha3_probe as probe

from ._loader import COMPONENT, run_tree, strip_imports


class Store:
    def __init__(self):
        self.saved = None
        self.fail_save = False

    async def async_load(self):
        return self.saved

    async def async_save(self, data):
        if self.fail_save:
            raise OSError("synthetic storage failure")
        self.saved = dict(data)


def load_prober(store, probe_objects, verify_identity):
    tree = ast.parse((COMPONENT / "alpha3_prober.py").read_text())
    tree.body = strip_imports(tree.body)
    namespace = {
        "asyncio": asyncio,
        "asynccontextmanager": asynccontextmanager,
        "datetime": __import__("datetime").datetime,
        "UTC": __import__("datetime").UTC,
        "Store": lambda *args: store,
        "HomeAssistantError": RuntimeError,
        "BleTransport": Mock(),
        "bluetooth": NS(),
        "PROBES": probe.PROBES,
        "probe_objects": probe_objects,
        "verify_identity": verify_identity,
        "__package__": "custom_components.grundfos_ble",
    }
    run_tree(tree, "actual_alpha3_prober", namespace)
    return namespace


def all_ok():
    return {s.key: {"ref": str(s.ref), "outcome": "ok", "data_hex": "00"} for s in probe.PROBES}


class ProberTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = Store()
        self.transport = NS(connect=AsyncMock(), disconnect=AsyncMock())
        self.probe_objects = AsyncMock(return_value=all_ok())
        self.verify = AsyncMock()
        ns = load_prober(self.store, self.probe_objects, self.verify)
        self.coordinator = NS(
            address="pump",
            source="NUC",
            paused=False,
            stopping=False,
            poll_task=None,
            async_wait_idle=AsyncMock(),
            async_request_refresh=AsyncMock(),
            async_update_listeners=Mock(),
        )
        coord = self.coordinator
        coord.pause_polling = lambda: setattr(coord, "paused", True)
        coord.resume_polling = lambda: setattr(coord, "paused", False)
        hass = NS(config_entries=NS(flow=NS(async_progress_by_handler=lambda d: [])))
        self.prober = ns["Alpha3Prober"](hass, NS(entry_id="entry"), coord)
        self.prober._transport = Mock(return_value=self.transport)
        await self.prober.async_initialize()

    async def test_success_pauses_polling_stores_raw_and_resumes(self):
        seen = {}

        async def run(transport, specs, **kwargs):
            seen["paused"] = self.coordinator.paused
            seen["specs"] = specs
            return all_ok()

        self.probe_objects.side_effect = run
        await self.prober.async_probe()
        self.assertTrue(seen["paused"])
        self.assertFalse(self.coordinator.paused)
        self.assertIs(seen["specs"], probe.PROBES)
        self.verify.assert_awaited_once_with(self.transport, "NUC")
        self.transport.disconnect.assert_awaited_once()
        self.assertTrue(self.store.saved["ok"])
        self.assertEqual(len(self.store.saved["results"]), len(probe.PROBES))
        self.assertTrue(self.prober.report["ok"])
        self.assertEqual(set(self.prober.report["outcomes"].values()), {"ok"})
        self.assertNotIn("data_hex", str(self.prober.report))
        self.assertIn("results", self.prober.diagnostics_data)
        self.coordinator.async_request_refresh.assert_awaited_once()

    async def test_identity_mismatch_sends_no_probe_and_disconnects(self):
        self.verify.side_effect = ValueError("identity or firmware differs")
        with self.assertRaises(RuntimeError):
            await self.prober.async_probe()
        self.probe_objects.assert_not_awaited()
        self.transport.disconnect.assert_awaited_once()
        self.assertIsNone(self.store.saved)
        self.assertEqual(self.prober.report["phase"], "identity")
        self.assertFalse(self.coordinator.paused)

    async def test_stopped_run_is_stored_but_not_ok(self):
        results = all_ok()
        results["energy"] = {"ref": "87/1", "outcome": "stopped", "error_type": "RequestTimeout"}
        self.probe_objects.return_value = results
        await self.prober.async_probe()
        self.assertFalse(self.store.saved["ok"])
        self.assertFalse(self.prober.report["ok"])

    async def test_partial_run_is_not_ok(self):
        self.probe_objects.return_value = dict(list(all_ok().items())[:3])
        await self.prober.async_probe()
        self.assertFalse(self.prober.report["ok"])

    async def test_no_second_session_while_polling_paused_or_busy(self):
        self.coordinator.paused = True
        with self.assertRaises(RuntimeError):
            await self.prober.async_probe()
        self.coordinator.paused = False
        self.prober.busy = True
        with self.assertRaises(RuntimeError):
            await self.prober.async_probe()
        self.probe_objects.assert_not_awaited()
        self.transport.connect.assert_not_awaited()

    async def test_exception_is_reported_without_retry_or_message(self):
        self.probe_objects.side_effect = OSError("secret AA:BB:CC:DD:EE:FF")
        with self.assertRaises(RuntimeError) as ctx:
            await self.prober.async_probe()
        self.assertNotIn("AA:BB:CC", str(ctx.exception))
        self.assertNotIn("AA:BB:CC", str(self.prober.report))
        self.assertEqual(self.probe_objects.await_count, 1)
        self.assertEqual(self.transport.connect.await_count, 1)

    async def test_stored_report_is_restored_after_restart(self):
        self.store.saved = {"time": "t", "ok": True, "results": all_ok()}
        await self.prober.async_initialize()
        self.assertEqual(self.prober.report["time"], "t")
        self.assertEqual(len(self.prober.results), len(probe.PROBES))


if __name__ == "__main__":
    unittest.main()
