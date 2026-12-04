"""Counter decoding with the real 2026-12-04 payloads of this pump; GET only."""

import asyncio
import importlib
import json
from pathlib import Path
import struct
import unittest

from grundfos_ble.genibus.apdu import Apdu, Operation
from grundfos_ble.genibus.objects import ObjectHeader, ObjectRef
from grundfos_ble.genibus.telegram import Telegram

counters = importlib.import_module("custom_components.grundfos_ble.alpha3_counters")
capture = importlib.import_module("custom_components.grundfos_ble.alpha3_capture")

REAL = json.loads(Path(__file__).parent.joinpath("fixtures", "probe-2026-12-04.json").read_text())[
    "results"
]


def frame(object_type, version, data, status=0):
    header = ObjectHeader(status, object_type, version, len(data)).encode()
    return Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, header + data),)).encode()


def real_frame(key):
    item = REAL[key]
    return frame(item["type"], item["version"], bytes.fromhex(item["data_hex"]))


class CounterTests(unittest.TestCase):
    def test_real_energy(self):
        value = counters.decode_counter_frame(counters.ENERGY, real_frame("energy"))
        self.assertAlmostEqual(value["energy_kwh"], 44.99931185, places=6)
        self.assertEqual(set(value), {"energy_kwh"})

    def test_real_statistics_version_2(self):
        value = counters.decode_counter_frame(counters.STATISTICS, real_frame("statistics"))
        self.assertEqual(value["operating_time_s"], 7530805)
        self.assertEqual(value["start_count"], 290)
        # Further fields (ALPHA2 GO layout, consistent with this pump's real answer).
        self.assertEqual(value["starts_last_hour"], 0)
        self.assertEqual(value["starts_last_24h"], 1)
        self.assertEqual(value["running_time_24h_s"], 79002)
        self.assertEqual(value["last_cycle_s"], 79002)
        self.assertEqual(value["power_ups"], 291)
        self.assertEqual(value["power_on_time_s"], 7531002)

    def test_statistics_version_1_is_accepted(self):
        data = bytearray(20)
        data[0:4] = (5).to_bytes(4, "big")
        data[8:12] = (3600).to_bytes(4, "big")
        value = counters.decode_counter_frame(counters.STATISTICS, frame(248, 1, bytes(data)))
        self.assertEqual(value["operating_time_s"], 3600)
        self.assertEqual(value["start_count"], 5)
        # Version 1 has no power-up fields.
        self.assertNotIn("power_ups", value)
        self.assertNotIn("power_on_time_s", value)

    def test_unconfirmed_layouts_are_refused(self):
        bad = [
            (counters.ENERGY, frame(232, 2, bytes(26))),
            (counters.ENERGY, frame(232, 1, bytes(25))),
            (counters.ENERGY, frame(999, 1, bytes(26))),
            (counters.STATISTICS, frame(248, 3, bytes(28))),
            (counters.STATISTICS, frame(248, 2, bytes(20))),
            (counters.STATISTICS, frame(232, 2, bytes(28))),
            (counters.STATISTICS, frame(0, 0, b"", status=4)),
        ]
        for spec, raw in bad:
            with self.subTest(spec=spec.name, raw=raw.hex()):
                with self.assertRaises(capture.LayoutError):
                    counters.decode_counter_frame(spec, raw)

    def test_implausible_values_are_refused(self):
        for value in (float("nan"), float("inf"), -1.0):
            data = struct.pack(">d", value) + bytes(18)
            with self.assertRaises(capture.LayoutError):
                counters.decode_counter_frame(counters.ENERGY, frame(232, 1, data))
        data = bytearray(28)
        data[8:12] = b"\xff\xff\xff\xff"  # negative as signed 32-bit
        with self.assertRaises(capture.LayoutError):
            counters.decode_counter_frame(counters.STATISTICS, frame(248, 2, bytes(data)))

    def test_allowlist_is_two_plain_gets(self):
        self.assertEqual(
            [spec.ref for spec in counters.COUNTER_READS],
            [ObjectRef(87, 1), ObjectRef(93, 1)],
        )
        for spec in counters.COUNTER_READS:
            request = counters.counter_request(spec)
            self.assertEqual(request.apdu.op, Operation.GET)
            self.assertEqual(request.apdu.data, spec.ref.to_bytes())
        with self.assertRaises(ValueError):
            counters.counter_request(
                counters.CounterSpec("x", ObjectRef(86, 6), 303, frozenset({(1, 7)}), ())
            )


class SnapshotTests(unittest.TestCase):
    """Counters ride on the existing session and never replace the other values."""

    def run_poll(self, replies):
        poll = importlib.import_module("custom_components.grundfos_ble.alpha3_poll")
        base = importlib.import_module("tests.alpha3.test_alpha3_poll")

        class Transport(base.Replay):
            async def request(self, telegram, **kwargs):
                index = len(self.requests)
                if index < 7:
                    return await super().request(telegram, **kwargs)
                self.requests.append(telegram)
                spec = counters.COUNTER_READS[index - 7]
                assert telegram.encode() == counters.counter_request(spec).encode()
                return Telegram.decode_reply(replies[index - 7])

        transport = Transport()
        result = asyncio.run(poll.read_snapshot(transport, include_counters=True))
        return result, transport

    def test_snapshot_with_real_counters(self):
        result, transport = self.run_poll([real_frame("energy"), real_frame("statistics")])
        self.assertAlmostEqual(result["flow_m3h"], 1.06410388, places=6)
        self.assertAlmostEqual(result["energy_kwh"], 44.99931185, places=6)
        self.assertEqual(result["start_count"], 290)
        self.assertEqual(len(transport.requests), 9)
        self.assertTrue(all(t.apdu.op == 0 for t in transport.requests))
        self.assertTrue(transport.disconnected)

    def test_unexpected_counter_layout_keeps_the_rest_of_the_poll(self):
        result, _ = self.run_poll([frame(232, 9, bytes(26)), real_frame("statistics")])
        self.assertIsNone(result["energy_kwh"])
        self.assertEqual(result["start_count"], 290)
        self.assertAlmostEqual(result["power_w"], 20.52807617, places=5)

    def test_counters_are_opt_in(self):
        poll = importlib.import_module("custom_components.grundfos_ble.alpha3_poll")
        base = importlib.import_module("tests.alpha3.test_alpha3_poll")
        result = asyncio.run(poll.read_snapshot(base.Replay()))
        self.assertNotIn("energy_kwh", result)


if __name__ == "__main__":
    unittest.main()
