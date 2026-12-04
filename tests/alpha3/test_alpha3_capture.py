"""Offline tests; generated telemetry is synthetic, never a hardware claim."""

import asyncio
from collections import deque
from dataclasses import replace
from pathlib import Path
import struct
import unittest

from custom_components.grundfos_ble.alpha3_capture import (
    FLOW_HEAD,
    MOTOR,
    READS,
    LayoutError,
    capture_alpha3,
    decode_frame,
    is_target,
    request_for,
)
from grundfos_ble import Identity, ProtocolError, Recorder, RequestTimeout
from grundfos_ble.genibus.apdu import Apdu, Operation
from grundfos_ble.genibus.objects import ObjectHeader, ObjectRef
from grundfos_ble.genibus.telegram import Telegram

TARGET = Identity(
    family=52,
    type=1,
    version=0,
    product_number="99371929",
    model="6m GSC ALPHA3 B",
    software_version="99365052V01.00.06.00429",
    ble_software_version="99365068V03.00.06.00001",
)


def synthetic_frame(spec, values=(), *, version=None, object_type=None, size=None):
    data = bytearray(spec.size if size is None else size)
    for offset, value in values:
        data[offset : offset + 4] = struct.pack(">f", value)
    header = ObjectHeader(
        0,
        spec.object_type if object_type is None else object_type,
        spec.version if version is None else version,
        len(data),
    )
    return Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, header.encode() + data),)).encode()


class FakeTransport:
    def __init__(self, replies, timeout=False):
        self.replies = iter(replies)
        self.is_connected = True
        self.reply_seen = False
        self.last_frames = deque()
        self.requests = []
        self.timeout = timeout

    async def request(self, telegram, **kwargs):
        self.requests.append(telegram)
        if self.timeout:
            self.is_connected = False
            raise RequestTimeout("synthetic timeout")
        self.reply_seen = True
        return Telegram.decode_reply(next(self.replies))


class Alpha3Tests(unittest.TestCase):
    def test_real_alpha3_telemetry_capture(self):
        frames = [
            bytes.fromhex(line[2:])
            for line in Path(__file__)
            .parent.joinpath("fixtures", "capture-2026-12-03-telemetry.hex")
            .read_text()
            .splitlines()
            if line.startswith(("> ", "< "))
        ]
        self.assertEqual(len(frames), 4)
        values = {}
        for index, spec in enumerate(READS):
            self.assertEqual(frames[index * 2], request_for(spec).encode())
            values.update(decode_frame(spec, frames[index * 2 + 1]))
        # Regression values from this recording; accuracy needs GO comparison.
        self.assertAlmostEqual(values["flow_m3h"], 1.06410388, places=6)
        self.assertAlmostEqual(values["head_m"], 2.87141875, places=6)
        self.assertAlmostEqual(values["voltage_v"], 209.19035339, places=5)
        self.assertAlmostEqual(values["current_a"], 0.083193965, places=7)
        self.assertAlmostEqual(values["power_w"], 20.52807617, places=5)
        self.assertAlmostEqual(values["speed_rpm"], 3741.72363281, places=5)

    def test_fixed_gets_match_documented_bytes(self):
        self.assertEqual(request_for(FLOW_HEAD).encode().hex(), "2707e7f80a035d0121521f")
        self.assertEqual(request_for(MOTOR).encode().hex(), "2707e7f80a035700458acd")
        for spec in READS:
            self.assertEqual(request_for(spec).apdu.op, Operation.GET)

    def test_reject_arbitrary_object(self):
        with self.assertRaises(ValueError):
            request_for(replace(FLOW_HEAD, ref=ObjectRef(86, 6)))

    def test_synthetic_flow_units(self):
        values = decode_frame(FLOW_HEAD, synthetic_frame(FLOW_HEAD, ((0, 0.001), (4, 20000))))
        self.assertAlmostEqual(values["flow_m3h"], 3.6, places=5)
        self.assertEqual(values["head_m"], 2.0)

    def test_synthetic_motor_offsets(self):
        values = decode_frame(
            MOTOR,
            synthetic_frame(
                MOTOR,
                (
                    (0, 230),
                    (8, 0.2),
                    (12, 20),
                    (20, 1800),
                ),
            ),
        )
        self.assertEqual(values["voltage_v"], 230)
        self.assertAlmostEqual(values["current_a"], 0.2)
        self.assertEqual(values["power_w"], 20)
        self.assertEqual(values["speed_rpm"], 1800)

    def test_unknown_layouts_rejected(self):
        for kwargs in (
            {"version": 2},
            {"object_type": 305},
            {"size": 25},
            {"size": 23},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(LayoutError):
                decode_frame(FLOW_HEAD, synthetic_frame(FLOW_HEAD, **kwargs))

    def test_swapped_reply_rejected(self):
        with self.assertRaises(LayoutError):
            decode_frame(FLOW_HEAD, synthetic_frame(MOTOR))

    def test_bad_crc_and_truncation_rejected(self):
        frame = synthetic_frame(FLOW_HEAD)
        for damaged in (frame[:-1], frame[:-1] + bytes([frame[-1] ^ 1])):
            with self.assertRaises(ProtocolError):
                decode_frame(FLOW_HEAD, damaged)

    def test_missing_and_invalid_numbers_become_none(self):
        for raw in (
            bytes.fromhex("7fffffff"),
            struct.pack(">f", float("nan")),
            struct.pack(">f", float("inf")),
            struct.pack(">f", -1),
        ):
            frame = synthetic_frame(FLOW_HEAD)
            telegram = Telegram.decode_reply(frame)
            payload = bytearray(telegram.apdu.data)
            payload[7:11] = raw
            frame = Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, bytes(payload)),)).encode()
            self.assertIsNone(decode_frame(FLOW_HEAD, frame)["flow_m3h"])

    def test_real_capture_identity_and_failure(self):
        frames = [
            bytes.fromhex(line[2:])
            for line in Path(__file__)
            .parent.joinpath("fixtures", "capture-2026-12-03.hex")
            .read_text()
            .splitlines()
            if line.startswith(("> ", "< "))
        ]
        self.assertEqual(len(frames), 16)
        for frame in frames:
            Telegram.decode(frame)
        product = Telegram.decode_reply(frames[5]).apdu.data.rstrip(b"\0").decode()
        self.assertEqual(product, "99371929")
        with self.assertRaises(LayoutError):
            decode_frame(FLOW_HEAD, frames[13])  # actual OPERATION_FAILED reply

    def test_identity_guard(self):
        identity = Identity(
            family=52,
            type=1,
            version=0,
            product_number="99371929",
            model="6m GSC ALPHA3 B",
            software_version="99365052V01.00.06.00429",
            ble_software_version="99365068V03.00.06.00001",
        )
        self.assertTrue(is_target(identity))
        for key, value in (
            ("family", 53),
            ("type", 7),
            ("product_number", "other"),
            ("software_version", "future"),
            ("ble_software_version", None),
        ):
            self.assertFalse(is_target(replace(identity, **{key: value})))

    def test_capture_is_bounded_and_get_only(self):
        transport = FakeTransport([synthetic_frame(FLOW_HEAD), synthetic_frame(MOTOR)])
        recorder = Recorder(transport)
        outcomes = asyncio.run(capture_alpha3(recorder, TARGET))
        self.assertEqual(len(recorder.exchanges), 2)
        self.assertEqual(len(outcomes), 2)
        self.assertTrue(all(t.apdu.op == Operation.GET for t in transport.requests))

    def test_timeout_stops_before_second_object(self):
        transport = FakeTransport([], timeout=True)
        outcomes = asyncio.run(capture_alpha3(Recorder(transport), TARGET))
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(outcomes, {"alpha3_flow_head": "RequestTimeout"})

    def test_bad_layout_recorded_without_values(self):
        transport = FakeTransport([synthetic_frame(FLOW_HEAD, version=2), synthetic_frame(MOTOR)])
        recorder = Recorder(transport)
        outcomes = asyncio.run(capture_alpha3(recorder, TARGET))
        self.assertEqual(outcomes["alpha3_flow_head"], "LayoutError")
        self.assertEqual(len(recorder.exchanges), 2)

    def test_wrong_identity_sends_nothing(self):
        transport = FakeTransport([])
        with self.assertRaises(ValueError):
            asyncio.run(capture_alpha3(Recorder(transport), replace(TARGET, type=7)))
        self.assertEqual(transport.requests, [])

    def test_wrong_class_or_ack_rejected(self):
        for apdu in (Apdu(2, 0, b""), Apdu(10, 2, b"")):
            frame = Telegram(0x24, 0xF8, 0xE7, (apdu,)).encode()
            with self.assertRaises(LayoutError):
                decode_frame(FLOW_HEAD, frame)

    def test_extra_object_rejected(self):
        original = Telegram.decode_reply(synthetic_frame(FLOW_HEAD)).apdu.data
        frame = Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, original * 2),)).encode()
        with self.assertRaises(LayoutError):
            decode_frame(FLOW_HEAD, frame)


if __name__ == "__main__":
    unittest.main()
