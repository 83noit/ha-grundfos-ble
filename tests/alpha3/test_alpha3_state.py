"""State capture regression tests; no Bluetooth or HA access."""

import asyncio
from dataclasses import replace
from pathlib import Path
import unittest

from custom_components.grundfos_ble.alpha3_capture import (
    STATE_REFS,
    LayoutError,
    capture_operation_state,
    decode_state_frame,
    state_request,
)
from grundfos_ble import Recorder
from grundfos_ble.genibus.apdu import Operation
from grundfos_ble.genibus.objects import ObjectRef

from .test_alpha3_capture import TARGET, FakeTransport

REAL = bytes.fromhex("24 12 f8 e7 0a 0e 00 01 2f 01 00 00 07 01 00 0e 46 e0 c7 b6 ad 23")


class StateTests(unittest.TestCase):
    def test_real_three_object_capture(self):
        frames = [
            bytes.fromhex(line[2:])
            for line in Path(__file__)
            .parent.joinpath("fixtures", "capture-2026-12-03-state.hex")
            .read_text()
            .splitlines()
            if line.startswith(("> ", "< "))
        ]
        self.assertEqual(len(frames), 6)
        expected = ("00000e46de45a6", "01000e46e192ca", "00060e7fffffff")
        for index, ref in enumerate(STATE_REFS):
            self.assertEqual(frames[index * 2], state_request(ref).encode())
            value = decode_state_frame(ref, frames[index * 2 + 1])
            self.assertEqual(value["payload_hex"], expected[index])
            self.assertEqual(value["byte_2"], 14)
        self.assertIsNone(value["float_slot_raw"])

    def test_historical_effective_state(self):
        value = decode_state_frame(STATE_REFS[1], REAL)
        self.assertEqual(value["reference"], "86/8")
        self.assertEqual(value["payload_hex"], "01000e46e0c7b6")
        self.assertEqual((value["byte_0"], value["byte_1"], value["byte_2"]), (1, 0, 14))
        self.assertAlmostEqual(value["float_slot_raw"], 28771.85546875)

    def test_allowlist_get_only(self):
        for ref in STATE_REFS:
            request = state_request(ref)
            self.assertEqual(request.apdu.op, Operation.GET)
            self.assertEqual(request.apdu.data, ref.to_bytes())
        with self.assertRaises(ValueError):
            state_request(ObjectRef(86, 16))

    def test_sequential_capture_keeps_references(self):
        # Same-shaped synthetic repetition cannot validate the new live objects.
        transport = FakeTransport([REAL] * 3)
        recorder = Recorder(transport)
        values = asyncio.run(capture_operation_state(recorder, TARGET))
        self.assertEqual(list(values), ["86/6", "86/8", "86/10"])
        self.assertEqual(len(recorder.exchanges), 3)
        self.assertEqual(
            [r.apdu.data for r in transport.requests],
            [r.to_bytes() for r in STATE_REFS],
        )

    def test_timeout_stops_without_retry(self):
        transport = FakeTransport([], timeout=True)
        result = asyncio.run(capture_operation_state(Recorder(transport), TARGET))
        self.assertEqual(result, {"86/6": {"error": "RequestTimeout"}})
        self.assertEqual(len(transport.requests), 1)

    def test_wrong_identity_sends_nothing(self):
        transport = FakeTransport([])
        with self.assertRaises(ValueError):
            asyncio.run(capture_operation_state(Recorder(transport), replace(TARGET, family=53)))
        self.assertEqual(transport.requests, [])

    def test_wrong_layout_stops(self):
        from .test_alpha3_capture import MOTOR, synthetic_frame

        transport = FakeTransport([synthetic_frame(MOTOR), REAL])
        result = asyncio.run(capture_operation_state(Recorder(transport), TARGET))
        self.assertEqual(result, {"86/6": {"error": "LayoutError"}})
        self.assertEqual(len(transport.requests), 1)
        with self.assertRaises(LayoutError):
            decode_state_frame(STATE_REFS[0], synthetic_frame(MOTOR))

    def test_closed_connection_sends_nothing(self):
        transport = FakeTransport([])
        transport.is_connected = False
        self.assertEqual(asyncio.run(capture_operation_state(Recorder(transport), TARGET)), {})
        self.assertEqual(transport.requests, [])


if __name__ == "__main__":
    unittest.main()
