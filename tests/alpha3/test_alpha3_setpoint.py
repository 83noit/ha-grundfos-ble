"""Constant-pressure setpoint tests with the pump's real 2026-12-04 payloads; no Bluetooth."""

import asyncio
import json
from pathlib import Path
import struct
import unittest
from unittest.mock import patch

from custom_components.grundfos_ble import alpha3_modes as modes
from custom_components.grundfos_ble import alpha3_setpoint as sp
from custom_components.grundfos_ble.alpha3_capture import LayoutError
from grundfos_ble import RequestTimeout
from grundfos_ble.genibus.apdu import Apdu, Operation
from grundfos_ble.genibus.objects import ObjectHeader, ObjectRef
from grundfos_ble.genibus.telegram import Telegram

from .test_alpha3_modes import Pump, ack, state_frame
from .test_alpha3_poll import Replay, frames

REAL = json.loads(Path(__file__).parent.joinpath("fixtures", "probe-2026-12-04.json").read_text())[
    "results"
]
LIMITS_HEX = REAL["limits_constant_pressure"]["data_hex"]
SETPOINT_HEX = REAL["setpoint_constant_pressure"]["data_hex"]


def frame(object_type, data):
    header = ObjectHeader(0, object_type, 1, len(data)).encode()
    return Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, header + data),)).encode()


def limits_frame(hex_=LIMITS_HEX):
    return frame(301, bytes.fromhex(hex_))


def setpoint_frame(hex_=SETPOINT_HEX):
    return frame(302, bytes.fromhex(hex_))


def with_setpoint(pa, base_hex=SETPOINT_HEX):
    data = bytes.fromhex(base_hex)
    return (data[:2] + struct.pack(">f", pa) + data[6:]).hex()


class SeqTransport:
    """Replies in a fixed order: three states, two setpoint objects, ACK, and the read-back."""

    last_source = "NUC"

    def __init__(self, replies, fail_at=None):
        self.replies = replies
        self.fail_at = fail_at
        self.requests = []
        self.connected = False
        self.disconnected = False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.disconnected = True

    async def request(self, telegram, **kwargs):
        index = len(self.requests)
        self.requests.append(telegram)
        if index == self.fail_at:
            raise RequestTimeout("synthetic timeout")
        return Telegram.decode_reply(self.replies[index])


def full_session(new_pa, mode=14, ack_status=0, readback_pa=None, after_limits=LIMITS_HEX):
    after = with_setpoint(new_pa if readback_pa is None else readback_pa)
    return [
        *(state_frame(i, mode) for i in range(3)),
        limits_frame(),
        setpoint_frame(),
        ack(ack_status),
        limits_frame(after_limits),
        setpoint_frame(after),
        *(state_frame(i, mode) for i in range(3)),
    ]


def run(transport, new_pa):
    with patch.object(modes, "GrundfosPump", Pump):
        return asyncio.run(sp.run_setpoint_step(transport, expected_source="NUC", new_pa=new_pa))


class DecodeTests(unittest.TestCase):
    def test_real_limits_and_setpoint(self):
        limits = sp.decode_cp_frame(sp.CP_LIMITS, limits_frame())
        self.assertEqual(
            (limits["cp_limit_min_pa"], limits["cp_limit_default_pa"], limits["cp_limit_max_pa"]),
            (14706.0, 29412.0, 44118.0),
        )
        self.assertAlmostEqual(limits["cp_limit_min_pa"] / sp.PA_PER_M, 1.5)
        self.assertAlmostEqual(limits["cp_limit_max_pa"] / sp.PA_PER_M, 4.5)
        setpoint = sp.decode_cp_frame(sp.CP_SETPOINT, setpoint_frame())
        self.assertAlmostEqual(setpoint["cp_setpoint_pa"], 44117.65, places=1)

    def test_layout_changes_are_refused(self):
        bad = [
            (sp.CP_LIMITS, frame(301, bytes(27))),
            (sp.CP_LIMITS, frame(302, bytes(28))),
            (sp.CP_SETPOINT, frame(302, bytes(17))),
            (sp.CP_SETPOINT, frame(302, bytes(18))),  # setpoint zero
            (sp.CP_LIMITS, limits_frame("00" * 28)),  # min zero
        ]
        for spec, raw in bad:
            with self.subTest(spec=spec.name, raw=raw.hex()), self.assertRaises(LayoutError):
                sp.decode_cp_frame(spec, raw)

    def test_allowlist_is_two_plain_gets(self):
        self.assertEqual([s.ref for s in sp.CP_READS], [ObjectRef(86, 15), ObjectRef(86, 16)])
        for spec in sp.CP_READS:
            request = sp.cp_request(spec)
            self.assertEqual(request.apdu.op, Operation.GET)
            self.assertEqual(request.apdu.data, spec.ref.to_bytes())
        with self.assertRaises(ValueError):
            sp.cp_request(sp.SetpointSpec("x", ObjectRef(86, 6), 303, 7, ()))


class BuildTests(unittest.TestCase):
    limits = sp.decode_cp_frame(sp.CP_LIMITS, limits_frame())

    def test_only_the_setpoint_float_changes(self):
        new_pa = 2.9 * sp.PA_PER_M
        request = sp.build_setpoint_request(bytes.fromhex(SETPOINT_HEX), new_pa, self.limits)
        self.assertEqual(request.apdu.op, Operation.SET)
        self.assertEqual(request.apdu.data[:3], ObjectRef(86, 16).to_bytes())
        data = request.apdu.data[9:]
        old = bytes.fromhex(SETPOINT_HEX)
        self.assertEqual(data[:2], old[:2])  # feedback id kept
        self.assertEqual(data[6:], old[6:])  # gains kept
        self.assertAlmostEqual(struct.unpack(">f", data[2:6])[0], new_pa, places=1)

    def test_outside_the_pumps_own_limits_or_odd_input_is_refused(self):
        cases = [
            (14705.0, "limit"),
            (44119.0, "limit"),
            (float("nan"), "nan"),
            (float("inf"), "inf"),
        ]
        for value, name in cases:
            with self.subTest(case=name), self.assertRaises(modes.TestRefused):
                sp.build_setpoint_request(bytes.fromhex(SETPOINT_HEX), value, self.limits)
        with self.assertRaises(modes.TestRefused):
            sp.build_setpoint_request(bytes(17), 20000.0, self.limits)
        # Both limits themselves are allowed.
        for edge in (14706.0, 44118.0):
            sp.build_setpoint_request(bytes.fromhex(SETPOINT_HEX), edge, self.limits)


class StepTests(unittest.TestCase):
    NEW = 2.9 * sp.PA_PER_M

    def test_success_sends_exactly_one_set_and_reads_back(self):
        transport = SeqTransport(full_session(self.NEW))
        result = run(transport, self.NEW)
        sets = [r for r in transport.requests if r.apdu.op == Operation.SET]
        self.assertEqual(len(sets), 1)
        self.assertEqual(len(transport.requests), 11)
        self.assertEqual(result["mode"], 14)
        self.assertTrue(result["verified_in_session"])
        self.assertEqual(result["before_cp"]["86/16"]["payload_hex"], SETPOINT_HEX)
        self.assertEqual(result["after_cp"]["86/16"]["payload_hex"], result["expected_payload_hex"])
        # Every request before the SET and after the ACK is a GET.
        self.assertTrue(
            all(r.apdu.op == Operation.GET for r in transport.requests if r not in sets)
        )
        self.assertTrue(transport.disconnected)

    def test_other_modes_never_reach_the_set(self):
        for mode in (13, 15):
            transport = SeqTransport(full_session(self.NEW, mode=mode))
            with self.assertRaises(modes.TestRefused):
                run(transport, self.NEW)
            self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))

    def test_constant_pressure_mode_is_allowed(self):
        transport = SeqTransport(full_session(self.NEW, mode=0))
        self.assertEqual(run(transport, self.NEW)["mode"], 0)

    def test_value_outside_limits_is_refused_before_the_set(self):
        transport = SeqTransport(full_session(self.NEW))
        with self.assertRaises(modes.TestRefused):
            run(transport, 50000.0)
        self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))

    def test_negative_ack_is_uncertain_and_not_retried(self):
        transport = SeqTransport(full_session(self.NEW, ack_status=4))
        with self.assertRaises(modes.StateUncertain):
            run(transport, self.NEW)
        self.assertEqual(sum(r.apdu.op == Operation.SET for r in transport.requests), 1)

    def test_readback_mismatch_is_uncertain(self):
        transport = SeqTransport(full_session(self.NEW, readback_pa=self.NEW + 1))
        with self.assertRaises(modes.StateUncertain):
            run(transport, self.NEW)

    def test_changed_limits_after_the_set_are_uncertain(self):
        changed = LIMITS_HEX[:8] + "00000000" + LIMITS_HEX[16:]
        transport = SeqTransport(full_session(self.NEW, after_limits=changed))
        with self.assertRaises(modes.StateUncertain):
            run(transport, self.NEW)

    def test_timeout_after_the_set_is_uncertain_without_second_set(self):
        transport = SeqTransport(full_session(self.NEW), fail_at=8)
        with self.assertRaises(modes.StateUncertain):
            run(transport, self.NEW)
        self.assertEqual(sum(r.apdu.op == Operation.SET for r in transport.requests), 1)
        self.assertTrue(transport.disconnected)

    def test_timeout_before_the_set_sends_nothing(self):
        transport = SeqTransport(full_session(self.NEW), fail_at=3)
        with self.assertRaises(modes.TestRefused):
            run(transport, self.NEW)
        self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))


class ReconnectTests(unittest.TestCase):
    def verify(self, replies, payload):
        transport = SeqTransport(replies)
        with patch.object(modes, "GrundfosPump", Pump):
            return asyncio.run(
                sp.verify_setpoint_after_disconnect(
                    transport, expected_source="NUC", mode=14, expected_payload_hex=payload
                )
            )

    def test_reconnect_reads_only_and_checks_the_bytes(self):
        payload = with_setpoint(28431.6)
        replies = [
            *(state_frame(i, 14) for i in range(3)),
            limits_frame(),
            setpoint_frame(payload),
        ]
        result = self.verify(replies, payload)
        self.assertEqual(result["cp"]["86/16"]["payload_hex"], payload)
        with self.assertRaises(modes.TestRefused):
            self.verify(replies, with_setpoint(28000.0))


class SnapshotTests(unittest.TestCase):
    """The poll reads limits and setpoint (GET only) and exposes the effective setpoint slot."""

    def run_poll(self, cp_replies):
        from custom_components.grundfos_ble import alpha3_poll as poll

        state_frames = frames("capture-2026-12-03-state.hex")

        class Transport(Replay):
            async def request(self, telegram, **kwargs):
                index = len(self.requests)
                if index < 7:
                    return await super().request(telegram, **kwargs)
                self.requests.append(telegram)
                if index < 10:
                    return Telegram.decode_reply(state_frames[(index - 7) * 2 + 1])
                return Telegram.decode_reply(cp_replies[index - 10])

        transport = Transport()
        result = asyncio.run(poll.read_snapshot(transport, include_states=True, include_cp=True))
        return result, transport

    def test_snapshot_with_real_setpoint_objects(self):
        result, transport = self.run_poll([limits_frame(), setpoint_frame()])
        self.assertEqual(result["cp_limit_min_pa"], 14706.0)
        self.assertEqual(result["cp_limit_max_pa"], 44118.0)
        self.assertAlmostEqual(result["cp_setpoint_pa"], 44117.65, places=1)
        # Real 86/8 slot of the 2026-12-03 capture: the effective head target in pascal.
        self.assertAlmostEqual(result["effective_setpoint_pa"], 28873.39453125)
        self.assertEqual(len(transport.requests), 12)
        self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))

    def test_unexpected_layout_keeps_the_rest_of_the_poll(self):
        result, _ = self.run_poll([frame(301, bytes(27)), setpoint_frame()])
        self.assertIsNone(result["cp_limit_min_pa"])
        self.assertIsNotNone(result["cp_setpoint_pa"])
        self.assertEqual(result["control_mode_code"], 14)


if __name__ == "__main__":
    unittest.main()
