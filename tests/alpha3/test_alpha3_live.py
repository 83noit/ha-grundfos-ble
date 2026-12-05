"""Exercise actual adapter/coordinator/entity code with minimal HA API doubles.

These are focused unit tests, not a full Home Assistant integration test.
"""

import ast
import asyncio
from contextlib import suppress
from datetime import datetime, timedelta
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from grundfos_ble import GrundfosError

from ._loader import COMPONENT, run_tree, strip_imports


class Coordinator:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, hass, logger, **kwargs):
        self.hass = hass
        self.data = None
        self.last_update_success = False
        self.settings = kwargs

    async def async_shutdown(self):
        self.shutdown = True


class Entity:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, coordinator):
        self.coordinator = coordinator

    @property
    def available(self):
        return self.coordinator.last_update_success


class UpdateFailed(Exception):
    pass


def load_actual_module():
    tree = ast.parse((COMPONENT / "alpha3_live.py").read_text())
    tree.body = strip_imports(tree.body)
    classes = SimpleNamespace(
        VOLUME_FLOW_RATE="flow",
        POWER="power",
        VOLTAGE="voltage",
        CURRENT="current",
        TIMESTAMP="timestamp",
        ENERGY="energy",
        DURATION="duration",
        PRESSURE="pressure",
        ENUM="enum",
    )
    namespace = {
        "asyncio": asyncio,
        "datetime": datetime,
        "suppress": suppress,
        "timedelta": timedelta,
        "logging": logging,
        "time": SimpleNamespace(monotonic=lambda: 100),
        "GrundfosError": GrundfosError,
        "bluetooth": SimpleNamespace(),
        "BleTransport": Mock(),
        "read_snapshot": AsyncMock(),
        "parse_advertisement": lambda data: SimpleNamespace(button_pressed=False),
        "SensorEntityDescription": lambda **kwargs: SimpleNamespace(**kwargs),
        "SensorDeviceClass": classes,
        "SensorStateClass": SimpleNamespace(
            MEASUREMENT="measurement", TOTAL_INCREASING="total_increasing"
        ),
        "EntityCategory": SimpleNamespace(DIAGNOSTIC="diagnostic"),
        "Platform": SimpleNamespace(SENSOR="sensor"),
        "SensorEntity": type("SensorEntity", (), {}),
        "CoordinatorEntity": Entity,
        "DataUpdateCoordinator": Coordinator,
        "UpdateFailed": UpdateFailed,
        "DeviceInfo": lambda **kwargs: kwargs,
    }
    run_tree(tree, "actual_alpha3_live", namespace)
    return namespace


class LiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = load_actual_module()
        self.entry = SimpleNamespace(
            options={"alpha3_live": True},
            data={
                "address": "pump",
                "paired_source": "nuc",
                "collect_only": True,
                "family": 52,
                "type": 1,
                "model": "6m GSC ALPHA3 B",
                "software_version": "99365052V01.00.06.00429",
                "ble_software_version": "99365068V03.00.06.00001",
            },
        )
        self.coordinator = self.ns["Alpha3Coordinator"](None, self.entry)
        self.bt = self.ns["bluetooth"]
        self.bt.async_last_service_info = Mock(
            return_value=SimpleNamespace(time=95, service_data={})
        )
        self.bt.async_scanner_devices_by_address = Mock(
            return_value=[
                SimpleNamespace(ble_device="local-device", scanner=SimpleNamespace(source="nuc"))
            ]
        )

    async def test_source_pinned_and_interval_fixed(self):
        self.ns["read_snapshot"].return_value = {"power_w": 20}
        self.assertEqual(await self.coordinator._async_update_data(), {"power_w": 20})
        transport = self.ns["BleTransport"].return_value
        self.ns["read_snapshot"].assert_awaited_once_with(transport, expected_source="nuc")
        self.assertFalse(self.ns["BleTransport"].call_args.kwargs["pairing"])
        self.assertEqual(self.coordinator.settings["update_interval"], timedelta(seconds=60))

    async def test_no_recent_advertisement_sends_nothing(self):
        self.bt.async_last_service_info.return_value.time = 0
        with self.assertRaises(UpdateFailed):
            await self.coordinator._async_update_data()
        self.ns["BleTransport"].assert_not_called()

    async def test_missing_bonded_adapter_has_no_fallback(self):
        self.bt.async_scanner_devices_by_address.return_value = [
            SimpleNamespace(ble_device="proxy", scanner=SimpleNamespace(source="other"))
        ]
        with self.assertRaises(UpdateFailed):
            await self.coordinator._async_update_data()
        self.ns["BleTransport"].assert_not_called()

    async def test_button_window_is_reserved(self):
        self.ns["parse_advertisement"] = lambda data: SimpleNamespace(button_pressed=True)
        with self.assertRaises(UpdateFailed):
            await self.coordinator._async_update_data()
        self.ns["BleTransport"].assert_not_called()

    async def test_failure_does_not_expose_exception_text(self):
        self.ns["read_snapshot"].side_effect = ValueError("private detail")
        with self.assertRaises(UpdateFailed) as ctx:
            await self.coordinator._async_update_data()
        self.assertNotIn("private", str(ctx.exception))
        self.assertIsNone(self.coordinator.poll_task)

    async def test_unload_cancels_active_poll(self):
        started = asyncio.Event()
        cleaned = asyncio.Event()

        async def block(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        self.ns["read_snapshot"] = block
        task = asyncio.create_task(self.coordinator._async_update_data())
        await started.wait()
        await self.coordinator.async_stop()
        self.assertTrue(task.cancelled())
        self.assertTrue(cleaned.is_set())
        self.assertTrue(self.coordinator.shutdown)

    async def test_failed_or_missing_reading_is_unavailable(self):
        description = self.ns["SENSORS"][0]
        entity = self.ns["Alpha3Sensor"](self.coordinator, description)
        self.coordinator.data = {"flow_m3h": 1.0}
        self.assertFalse(entity.available)
        self.assertIsNone(entity.native_value)
        self.coordinator.last_update_success = True
        self.assertEqual(entity.native_value, 1.0)
        self.coordinator.data = {"flow_m3h": None}
        self.assertFalse(entity.available)

    async def test_live_requires_explicit_opt_in_and_matching_firmware(self):
        self.assertTrue(self.ns["live_enabled"](self.entry))
        self.entry.options = {}
        self.assertFalse(self.ns["live_enabled"](self.entry))
        self.entry.options = {"alpha3_live": True}
        self.entry.data["software_version"] = "other"
        self.assertFalse(self.ns["live_enabled"](self.entry))


if __name__ == "__main__":
    unittest.main()
