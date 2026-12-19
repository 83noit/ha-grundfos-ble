"""Entity/setup unit tests using HA API doubles, not a running HA instance."""

import ast
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

from ._loader import COMPONENT, run_tree, strip_imports


class Entity:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, coordinator):
        self.coordinator = coordinator

    @property
    def available(self):
        return self.coordinator.last_update_success


def load(name, namespace):
    tree = ast.parse((COMPONENT / name).read_text())
    tree.body = strip_imports(tree.body)
    run_tree(tree, name, namespace)
    return namespace


class AppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.controls = NS(
            locked=False,
            busy=False,
            report=None,
            async_select=AsyncMock(),
            async_acknowledge=AsyncMock(),
        )
        self.coord = NS(
            address="pump",
            device_info={},
            data={"control_mode_code": 14},
            last_update_success=True,
            controls=self.controls,
            stopping=False,
            paused=False,
        )
        self.select = load(
            "select.py",
            {
                "CoordinatorEntity": Entity,
                "SelectEntity": type("SelectEntity", (), {}),
                "MODE_OPTIONS": {
                    13: "radiator_autoadapt",
                    14: "underfloor_autoadapt",
                    15: "combined_autoadapt",
                },
            },
        )
        self.button = load(
            "button.py",
            {
                "CoordinatorEntity": Entity,
                "ButtonEntity": type("ButtonEntity", (), {}),
                "EntityCategory": NS(DIAGNOSTIC="diagnostic"),
            },
        )

    async def test_select_shows_effective_state_not_last_command(self):
        entity = self.select["Alpha3ModeSelect"](self.coord)
        self.assertEqual(entity.current_option, "underfloor_autoadapt")
        await entity.async_select_option("combined_autoadapt")
        self.controls.async_select.assert_awaited_once_with("combined_autoadapt")
        self.assertEqual(entity.current_option, "underfloor_autoadapt")
        self.coord.data["control_mode_code"] = 15
        self.assertEqual(entity.current_option, "combined_autoadapt")

    async def test_select_unavailable_on_lock_unknown_mode_or_failed_poll(self):
        entity = self.select["Alpha3ModeSelect"](self.coord)
        self.assertTrue(entity.available)
        self.controls.locked = True
        self.assertFalse(entity.available)
        self.controls.locked = False
        self.coord.data["control_mode_code"] = 99
        self.assertIsNone(entity.current_option)
        self.assertFalse(entity.available)
        self.coord.data["control_mode_code"] = 14
        self.coord.last_update_success = False
        self.assertFalse(entity.available)

    async def test_ack_button_only_available_for_idle_locked_controls(self):
        entity = self.button["Alpha3AcknowledgeButton"](self.coord)
        self.assertFalse(entity.available)
        self.controls.locked = True
        self.coord.last_update_success = False
        self.assertTrue(entity.available)
        await entity.async_press()
        self.controls.async_acknowledge.assert_awaited_once()
        self.controls.busy = True
        self.assertFalse(entity.available)

    async def test_platforms_do_not_create_controls_without_opt_in(self):
        added = []
        self.coord.controls = None
        for module in (self.select, self.button):
            await module["async_setup_entry"](None, NS(runtime_data=self.coord), added.extend)
        self.assertEqual(added, [])

    async def test_app_preparation_is_read_only_without_opt_in(self):
        initialized = AsyncMock()
        namespace = load(
            "alpha3_app.py",
            {
                "SensorEntityDescription": lambda **kw: NS(**kw),
                "EntityCategory": NS(DIAGNOSTIC="diagnostic"),
                "Platform": NS(
                    SENSOR="sensor",
                    SELECT="select",
                    BUTTON="button",
                    NUMBER="number",
                    SWITCH="switch",
                ),
                "Alpha3Controls": lambda *args: NS(async_initialize=initialized),
            },
        )
        await namespace["async_prepare_app"](None, NS(options={}), self.coord)
        self.assertEqual(self.coord.platforms, ["sensor"])
        self.assertEqual(
            self.coord.snapshot_options,
            {
                "include_states": True,
                "include_counters": True,
                "include_faults": True,
                "include_autonight": True,
                "include_cp": False,
            },
        )
        self.assertIsNone(self.coord.controls)
        initialized.assert_not_awaited()
        self.assertEqual(len(namespace["STATE_SENSORS"]), 3)

    async def test_app_opt_in_initializes_store_before_controls(self):
        initialized = AsyncMock()
        namespace = load(
            "alpha3_app.py",
            {
                "SensorEntityDescription": lambda **kw: NS(**kw),
                "EntityCategory": NS(DIAGNOSTIC="diagnostic"),
                "Platform": NS(
                    SENSOR="sensor",
                    SELECT="select",
                    BUTTON="button",
                    NUMBER="number",
                    SWITCH="switch",
                ),
                "Alpha3Controls": lambda *args: NS(async_initialize=initialized),
            },
        )
        await namespace["async_prepare_app"](
            None, NS(options={"alpha3_controls": True}), self.coord
        )
        initialized.assert_awaited_once()
        self.assertEqual(self.coord.platforms, ["sensor", "select", "button", "number", "switch"])
        self.assertTrue(self.coord.snapshot_options["include_cp"])


if __name__ == "__main__":
    unittest.main()
