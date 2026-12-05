"""Night setback status with the pump's real 2026-12-04 answer; GET only, no Bluetooth."""

import asyncio
import json
from pathlib import Path
import unittest

from custom_components.grundfos_ble import alpha3_autonight as night
from custom_components.grundfos_ble import alpha3_poll as poll
from custom_components.grundfos_ble.alpha3_capture import LayoutError
from grundfos_ble.genibus.apdu import Apdu, Operation
from grundfos_ble.genibus.objects import ObjectHeader
from grundfos_ble.genibus.telegram import Telegram

from .test_alpha3_poll import Replay

REAL = json.loads(Path(__file__).parent.joinpath("fixtures", "probe-2026-12-04.json").read_text())[
    "results"
]["autonight"]


def frame(object_type, version, data, status=0):
    header = ObjectHeader(status, object_type, version, len(data)).encode()
    return Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, header + data),)).encode()


class DecodeTests(unittest.TestCase):
    def test_real_answer_is_off(self):
        raw = frame(REAL["type"], REAL["version"], bytes.fromhex(REAL["data_hex"]))
        self.assertEqual(night.decode_autonight_frame(raw), {"autonight": "off"})

    def test_one_means_on(self):
        self.assertEqual(night.decode_autonight_frame(frame(333, 1, b"\x01")), {"autonight": "on"})

    def test_unconfirmed_layouts_and_values_are_refused(self):
        bad = [
            frame(333, 2, b"\x00"),
            frame(332, 1, b"\x00"),
            frame(333, 1, b"\x00\x00"),
            frame(333, 1, b"\x02"),
            frame(0, 0, b"", status=4),
        ]
        for raw in bad:
            with self.subTest(raw=raw.hex()), self.assertRaises(LayoutError):
                night.decode_autonight_frame(raw)

    def test_request_is_one_plain_get(self):
        request = night.autonight_request()
        self.assertEqual(request.apdu.op, Operation.GET)
        self.assertEqual(request.apdu.data, night.AUTONIGHT_REF.to_bytes())


class SnapshotTests(unittest.TestCase):
    def run_poll(self, reply):
        class Transport(Replay):
            async def request(self, telegram, **kwargs):
                index = len(self.requests)
                if index < 7:
                    return await super().request(telegram, **kwargs)
                self.requests.append(telegram)
                return Telegram.decode_reply(reply)

        transport = Transport()
        result = asyncio.run(poll.read_snapshot(transport, include_autonight=True))
        return result, transport

    def test_snapshot_carries_the_status(self):
        result, transport = self.run_poll(frame(333, 1, b"\x00"))
        self.assertEqual(result["autonight"], "off")
        self.assertEqual(len(transport.requests), 8)
        self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))

    def test_unexpected_layout_keeps_the_rest_of_the_poll(self):
        result, _ = self.run_poll(frame(333, 2, b"\x00"))
        self.assertIsNone(result["autonight"])
        self.assertIn("power_w", result)


if __name__ == "__main__":
    unittest.main()
