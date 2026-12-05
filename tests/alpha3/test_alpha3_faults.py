"""Alarm and warning readers with the pump's real 2026-12-04 answers; no Bluetooth."""

import asyncio
import json
from pathlib import Path
import unittest

from custom_components.grundfos_ble import alpha3_faults as faults
from custom_components.grundfos_ble import alpha3_poll as poll
from custom_components.grundfos_ble.alpha3_capture import LayoutError
from grundfos_ble.genibus.apdu import Apdu, Operation
from grundfos_ble.genibus.objects import ObjectHeader, ObjectRef
from grundfos_ble.genibus.telegram import Telegram

from .test_alpha3_poll import Replay

REAL = json.loads(Path(__file__).parent.joinpath("fixtures", "probe-2026-12-04.json").read_text())[
    "results"
]


def frame(object_type, version, data, status=0):
    header = ObjectHeader(status, object_type, version, len(data)).encode()
    return Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, header + data),)).encode()


class DecodeTests(unittest.TestCase):
    def test_real_answers_mean_no_active_codes(self):
        for spec, key in ((faults.ALARMS, "alarms"), (faults.WARNINGS, "warnings")):
            item = REAL[key]
            raw = frame(item["type"], item["version"], bytes.fromhex(item["data_hex"]))
            self.assertEqual(
                faults.decode_fault_frame(spec, raw), {spec.count_key: 0, spec.codes_key: []}
            )

    def test_codes_are_reported_raw_until_the_terminator(self):
        value = faults.decode_fault_frame(faults.ALARMS, frame(233, 1, bytes.fromhex("00070009")))
        self.assertEqual(value, {"alarm_count": 2, "alarm_codes": [7, 9]})
        value = faults.decode_fault_frame(
            faults.WARNINGS, frame(233, 1, bytes.fromhex("0007000000090000"))
        )
        self.assertEqual(value, {"warning_count": 1, "warning_codes": [7]})

    def test_unconfirmed_layouts_are_refused(self):
        bad = [
            frame(233, 2, bytes(2)),
            frame(232, 1, bytes(2)),
            frame(233, 1, bytes(3)),
            frame(233, 1, b""),
            frame(233, 1, bytes(40)),
            frame(0, 0, b"", status=4),
        ]
        for raw in bad:
            with self.subTest(raw=raw.hex()), self.assertRaises(LayoutError):
                faults.decode_fault_frame(faults.ALARMS, raw)

    def test_allowlist_is_two_plain_gets(self):
        self.assertEqual([s.ref for s in faults.FAULT_READS], [ObjectRef(88, 0), ObjectRef(88, 11)])
        for spec in faults.FAULT_READS:
            request = faults.fault_request(spec)
            self.assertEqual(request.apdu.op, Operation.GET)
            self.assertEqual(request.apdu.data, spec.ref.to_bytes())
        with self.assertRaises(ValueError):
            faults.fault_request(faults.FaultSpec("x", ObjectRef(86, 6), "a", "b"))


class SnapshotTests(unittest.TestCase):
    def run_poll(self, replies):
        class Transport(Replay):
            async def request(self, telegram, **kwargs):
                index = len(self.requests)
                if index < 7:
                    return await super().request(telegram, **kwargs)
                self.requests.append(telegram)
                return Telegram.decode_reply(replies[index - 7])

        transport = Transport()
        result = asyncio.run(poll.read_snapshot(transport, include_faults=True))
        return result, transport

    def test_snapshot_carries_counts_and_codes(self):
        result, transport = self.run_poll(
            [frame(233, 1, bytes(2)), frame(233, 1, bytes.fromhex("0007"))]
        )
        self.assertEqual(result["alarm_count"], 0)
        self.assertEqual(result["alarm_codes"], [])
        self.assertEqual(result["warning_codes"], [7])
        self.assertEqual(len(transport.requests), 9)
        self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))

    def test_unexpected_layout_keeps_the_rest_of_the_poll(self):
        result, _ = self.run_poll([frame(233, 2, bytes(2)), frame(233, 1, bytes(2))])
        self.assertIsNone(result["alarm_count"])
        self.assertIsNone(result["alarm_codes"])
        self.assertEqual(result["warning_count"], 0)
        self.assertIn("power_w", result)


if __name__ == "__main__":
    unittest.main()
