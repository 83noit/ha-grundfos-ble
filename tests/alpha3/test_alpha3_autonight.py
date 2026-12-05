"""Night setback status with the pump's real 2026-12-04 answer; GET only, no Bluetooth."""

import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from custom_components.grundfos_ble import alpha3_autonight as night
from custom_components.grundfos_ble import alpha3_modes as modes
from custom_components.grundfos_ble import alpha3_poll as poll
from custom_components.grundfos_ble.alpha3_capture import LayoutError
from grundfos_ble.genibus.apdu import Apdu, Operation
from grundfos_ble.genibus.objects import ObjectHeader
from grundfos_ble.genibus.telegram import Telegram

from .test_alpha3_modes import Pump, ack, state_frame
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


class SeqTransport:
    """Replies in a fixed order; records every request."""

    last_source = "NUC"

    def __init__(self, replies, fail_at=None):
        self.replies = replies
        self.fail_at = fail_at
        self.requests = []
        self.disconnected = False

    async def connect(self):
        return None

    async def disconnect(self):
        self.disconnected = True

    async def request(self, telegram, **kwargs):
        index = len(self.requests)
        self.requests.append(telegram)
        if index == self.fail_at:
            raise TimeoutError
        return Telegram.decode_reply(self.replies[index])


def night_frame(enabled):
    return frame(333, 1, b"\x01" if enabled else b"\x00")


def session(old_on, new_on, *, ack_status=0, mode=14, readbacks=1):
    """Three states, the current status, the ACK, the read-back(s) and three states."""
    return [
        *(state_frame(i, mode) for i in range(3)),
        night_frame(old_on),
        ack(ack_status),
        *([night_frame(new_on)] * readbacks),
        *(state_frame(i, mode) for i in range(3)),
    ]


def run(transport, enabled):
    with patch.object(modes, "GrundfosPump", Pump), patch.object(modes, "SETTLE_PAUSE", 0):
        return asyncio.run(
            night.run_autonight_step(transport, expected_source="NUC", enabled=enabled)
        )


class WriteTests(unittest.TestCase):
    def test_request_changes_only_the_one_byte(self):
        for current, enabled, byte in (("off", True, "01"), ("on", False, "00")):
            request = night.build_autonight_request(current, enabled)
            self.assertEqual(request.apdu.op, Operation.SET)
            self.assertEqual(request.apdu.data.hex(), f"5a0008014d01000001{byte}")
        with self.assertRaises(modes.TestRefused):
            night.build_autonight_request("unknown", True)

    def test_success_sends_exactly_one_set_and_reads_back(self):
        transport = SeqTransport(session(False, True))
        result = run(transport, True)
        sets = [r for r in transport.requests if r.apdu.op == Operation.SET]
        self.assertEqual(len(sets), 1)
        self.assertEqual(len(transport.requests), 9)
        self.assertEqual((result["old"], result["new"], result["mode"]), ("off", "on", 14))
        self.assertTrue(transport.disconnected)

    def test_same_value_is_refused_before_any_set(self):
        transport = SeqTransport(session(True, True))
        with self.assertRaises(modes.TestRefused):
            run(transport, True)
        self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))

    def test_unexpected_state_blocks_the_set(self):
        transport = SeqTransport(session(False, True, mode=7))
        with self.assertRaises(modes.TestRefused):
            run(transport, True)
        self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))

    def test_negative_ack_is_uncertain_and_not_retried(self):
        transport = SeqTransport(session(False, True, ack_status=4))
        with self.assertRaises(modes.StateUncertain):
            run(transport, True)
        self.assertEqual(sum(r.apdu.op == Operation.SET for r in transport.requests), 1)

    def test_status_that_settles_is_read_again_without_a_second_set(self):
        replies = session(False, True)
        replies.insert(5, night_frame(False))  # first read-back still shows the old value
        transport = SeqTransport(replies)
        result = run(transport, True)
        self.assertTrue(result["verified_in_session"])
        self.assertEqual(sum(r.apdu.op == Operation.SET for r in transport.requests), 1)

    def test_status_that_never_settles_is_uncertain(self):
        replies = session(False, False, readbacks=modes.SETTLE_READS)
        transport = SeqTransport(replies)
        with self.assertRaises(modes.StateUncertain):
            run(transport, True)
        self.assertEqual(sum(r.apdu.op == Operation.SET for r in transport.requests), 1)

    def test_timeout_after_the_set_is_uncertain_without_second_set(self):
        transport = SeqTransport(session(False, True), fail_at=6)
        with self.assertRaises(modes.StateUncertain):
            run(transport, True)
        self.assertEqual(sum(r.apdu.op == Operation.SET for r in transport.requests), 1)
        self.assertTrue(transport.disconnected)

    def test_reconnect_check_reads_only(self):
        replies = [*(state_frame(i, 14) for i in range(3)), night_frame(True)]
        transport = SeqTransport(replies)
        with patch.object(modes, "GrundfosPump", Pump):
            result = asyncio.run(
                night.verify_autonight_after_disconnect(
                    transport, expected_source="NUC", mode=14, enabled=True
                )
            )
        self.assertEqual(result["autonight"], "on")
        self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))
        with patch.object(modes, "GrundfosPump", Pump), self.assertRaises(modes.TestRefused):
            asyncio.run(
                night.verify_autonight_after_disconnect(
                    SeqTransport([*replies[:3], night_frame(False)]),
                    expected_source="NUC",
                    mode=14,
                    enabled=True,
                )
            )


if __name__ == "__main__":
    unittest.main()
