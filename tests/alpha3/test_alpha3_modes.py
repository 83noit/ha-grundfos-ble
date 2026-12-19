"""Synthetic write tests: nothing here connects to Bluetooth."""

import asyncio
from dataclasses import replace
import importlib
import unittest
from unittest.mock import patch

from grundfos_ble import RequestTimeout
from grundfos_ble.genibus.apdu import Apdu, Operation
from grundfos_ble.genibus.telegram import Telegram

from .test_alpha3_capture import TARGET
from .test_alpha3_poll import Replay, frames

write = importlib.import_module("custom_components.grundfos_ble.alpha3_modes")
real_states = frames("capture-2026-12-03-state.hex")[1::2]


def state_frame(index, mode=14, source=None):
    parsed = Telegram.decode_reply(real_states[index])
    payload = bytearray(parsed.apdu.data)
    payload[9] = mode
    if source is not None:
        payload[7] = source
    return Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, bytes(payload)),)).encode()


def ack(status=0):
    return Telegram(0x24, 0xF8, 0xE7, (Apdu(10, 0, bytes((status,))),)).encode()


class WriteReplay(Replay):
    last_source = "NUC"

    def __init__(self, mode=14, target=15, fail_at=None, status=0):
        super().__init__(fail_at=fail_at)
        self.responses = [state_frame(i, mode) for i in range(3)]
        self.responses += [ack(status)]
        self.responses += [state_frame(i, target) for i in range(3)]

    async def request(self, telegram, **kwargs):
        i = len(self.requests)
        self.requests.append(telegram)
        if i == self.fail_at:
            raise RequestTimeout("synthetic timeout")
        return Telegram.decode_reply(self.responses[i])


class Pump:
    identity = TARGET

    def __init__(self, transport, allow_writes):
        assert allow_writes is False  # Existing global setter gate untouched.

    async def read_identity(self, **kwargs):
        return self.identity

    async def read_string(self, index):
        return {
            8: self.identity.product_number,
            19: self.identity.model,
            50: self.identity.software_version,
            58: self.identity.ble_software_version,
        }[index]


class WriteTests(unittest.TestCase):
    def run_step(self, transport, step="to_combined", confirmation=None, diagnostic=None):
        with patch.object(write, "GrundfosPump", Pump):
            return asyncio.run(
                write.run_mode_step(
                    transport,
                    expected_source="NUC",
                    step=step,
                    confirmation=write.CONFIRMATION if confirmation is None else confirmation,
                    diagnostic=diagnostic,
                )
            )

    def test_only_approved_pair_and_exact_layout(self):
        raw = bytes.fromhex("00060e7fffffff")
        packet = write.build_mode_request(raw, 14, 15)
        self.assertEqual(packet.apdu.op, Operation.SET)
        self.assertEqual(packet.apdu.data.hex(), "56000a012f0100000700060f7fffffff")
        for old, new in ((14, 7), (15, 13), (14, 14)):
            with self.assertRaises(write.TestRefused):
                write.build_mode_request(raw, old, new)
        with self.assertRaises(write.TestRefused):
            write.build_mode_request(bytes.fromhex("00060e00000000"), 14, 15)

    def test_forward_and_reverse_send_one_set_each(self):
        for step, old, new in (("to_combined", 14, 15), ("restore_underfloor", 15, 14)):
            transport = WriteReplay(old, new)
            result = self.run_step(transport, step)
            self.assertTrue(result["verified_in_session"])
            self.assertFalse(result["disconnect_verified"])
            self.assertEqual(sum(r.apdu.op == Operation.SET for r in transport.requests), 1)
            self.assertTrue(transport.disconnected)

    def test_radiator_steps_send_one_set_each(self):
        for step, old, new in (
            ("to_radiator", 14, 13),
            ("radiator_to_underfloor", 13, 14),
        ):
            transport = WriteReplay(old, new)
            result = self.run_step(transport, step)
            self.assertTrue(result["verified_in_session"])
            sets = [r for r in transport.requests if r.apdu.op == Operation.SET]
            self.assertEqual(len(sets), 1)
            # Only the control-mode byte of 86/10 changes; sentinel bytes kept.
            self.assertEqual(sets[0].apdu.data.hex(), f"56000a012f010000070006{new:02x}7fffffff")
        for old, new in ((13, 15), (15, 13)):
            with self.assertRaises(write.TestRefused):
                raw = bytes.fromhex(f"0006{old:02x}7fffffff")
                write.build_mode_request(raw, old, new)

    def test_proportional_and_constant_curve_steps_send_one_set_each(self):
        steps = {
            "to_proportional_from_cp": (0, 1),
            "proportional_to_cp": (1, 0),
            "to_proportional_from_underfloor": (14, 1),
            "proportional_to_underfloor": (1, 14),
            "to_constant_curve_from_cp": (0, 2),
            "constant_curve_to_cp": (2, 0),
            "to_constant_curve_from_underfloor": (14, 2),
            "constant_curve_to_underfloor": (2, 14),
        }
        for step, (old, new) in steps.items():
            with self.subTest(step=step):
                transport = WriteReplay(old, new)
                result = self.run_step(transport, step)
                self.assertTrue(result["verified_in_session"])
                sets = [r for r in transport.requests if r.apdu.op == Operation.SET]
                self.assertEqual(len(sets), 1)
                self.assertEqual(
                    sets[0].apdu.data.hex(), f"56000a012f010000070006{new:02x}7fffffff"
                )

    def test_other_pairs_among_the_new_modes_are_refused(self):
        for old, new in ((1, 2), (2, 1), (13, 1), (1, 13), (15, 2), (2, 15), (1, 15)):
            with self.subTest(old=old, new=new), self.assertRaises(write.TestRefused):
                write.build_mode_request(bytes.fromhex(f"0006{old:02x}7fffffff"), old, new)

    def test_state_that_settles_after_the_ack_is_read_again_without_a_second_set(self):
        transport = WriteReplay(14, 15)
        # The first read after the ACK still shows the old mode (as the pump did for mode 2).
        stale = [state_frame(i, 14) for i in range(3)]
        transport.responses = transport.responses[:4] + stale + transport.responses[4:]
        with patch.object(write, "SETTLE_PAUSE", 0):
            result = self.run_step(transport, "to_combined")
        self.assertTrue(result["verified_in_session"])
        sets = [r for r in transport.requests if r.apdu.op == Operation.SET]
        self.assertEqual(len(sets), 1)
        self.assertEqual(len(transport.requests), 10)
        self.assertTrue(
            all(r.apdu.op == Operation.GET for r in transport.requests if r not in sets)
        )

    def test_state_that_never_settles_is_uncertain_after_three_reads(self):
        transport = WriteReplay(14, 15)
        stale = [state_frame(i, 14) for i in range(3)] * 3
        transport.responses = transport.responses[:4] + stale
        with patch.object(write, "SETTLE_PAUSE", 0), self.assertRaises(write.StateUncertain):
            self.run_step(transport, "to_combined")
        self.assertEqual(sum(r.apdu.op == Operation.SET for r in transport.requests), 1)
        self.assertEqual(len(transport.requests), 4 + 9)

    def test_setpoint_slot_is_pascal_only_in_pressure_modes(self):
        for mode in (0, 1, 13, 14, 15):
            self.assertEqual(write.slot_pressure(mode, 19607.8), 19607.8)
        self.assertIsNone(write.slot_pressure(2, 3800.0))  # rpm in the constant curve
        self.assertIsNone(write.slot_pressure(None, 1.0))

    def test_wrong_confirmation_never_connects(self):
        transport = WriteReplay()
        with self.assertRaises(write.TestRefused):
            self.run_step(transport, confirmation="no")
        self.assertFalse(transport.connected)
        self.assertEqual(transport.requests, [])

    def test_wrong_adapter_never_sends(self):
        transport = WriteReplay()
        transport.last_source = "other"
        with self.assertRaises(write.TestRefused):
            self.run_step(transport)
        self.assertEqual(transport.requests, [])
        self.assertTrue(transport.disconnected)

    def test_wrong_firmware_never_sends(self):
        transport = WriteReplay()
        with patch.object(Pump, "identity", replace(TARGET, software_version="other")):
            with self.assertRaises(write.TestRefused):
                self.run_step(transport)
        self.assertEqual(transport.requests, [])

    def test_changed_baseline_blocks_set(self):
        for index in range(3):
            transport = WriteReplay()
            transport.responses[index] = state_frame(index, 7)
            with self.assertRaises(write.TestRefused):
                self.run_step(transport)
            self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))

    def test_source_change_after_set_is_uncertain(self):
        transport = WriteReplay()
        transport.responses[5] = state_frame(1, 15, source=2)
        with self.assertRaises(write.StateUncertain):
            self.run_step(transport)
        self.assertTrue(transport.disconnected)

    def test_every_request_timeout_stops_without_retry(self):
        for index in range(7):
            transport = WriteReplay(fail_at=index)
            error = write.TestRefused if index < 3 else write.StateUncertain
            with self.assertRaises(error):
                self.run_step(transport)
            self.assertEqual(len(transport.requests), index + 1)
            self.assertTrue(transport.disconnected)

    def test_negative_ack_stops_without_followup(self):
        transport = WriteReplay(status=4)
        with self.assertRaises(write.StateUncertain):
            self.run_step(transport)
        self.assertEqual(len(transport.requests), 4)

    def test_bad_ack_crc_is_uncertain(self):
        transport = WriteReplay()
        frame = transport.responses[3]
        transport.responses[3] = frame[:-1] + bytes((frame[-1] ^ 1,))
        with self.assertRaises(write.StateUncertain):
            self.run_step(transport)
        self.assertEqual(len(transport.requests), 4)
        self.assertTrue(transport.disconnected)

    def test_cancel_during_set_disconnects_without_retry(self):
        transport = WriteReplay()
        original = transport.request

        async def cancel_set(telegram, **kwargs):
            if telegram.apdu.op == Operation.SET:
                transport.requests.append(telegram)
                raise asyncio.CancelledError
            return await original(telegram, **kwargs)

        transport.request = cancel_set
        with self.assertRaises(asyncio.CancelledError):
            self.run_step(transport)
        self.assertEqual(len(transport.requests), 4)
        self.assertTrue(transport.disconnected)

    def test_unchanged_effective_mode_is_not_success(self):
        transport = WriteReplay(target=14)
        with self.assertRaises(write.StateUncertain):
            self.run_step(transport)

    def test_failed_checks_preserve_ack_and_raw_snapshots(self):
        diagnostic = {}
        transport = WriteReplay(target=14)
        # The state never reaches the target: the settle reads see the same answers again.
        transport.responses += transport.responses[4:] * (write.SETTLE_READS - 1)
        with patch.object(write, "SETTLE_PAUSE", 0), self.assertRaises(write.StateUncertain):
            self.run_step(transport, diagnostic=diagnostic)
        self.assertEqual(diagnostic["phase"], "check_after")
        self.assertTrue(diagnostic["set_attempted"])
        self.assertTrue(diagnostic["ack_confirmed"])
        self.assertEqual(diagnostic["ack_status"], 0)
        self.assertEqual(diagnostic["after"]["86/8"]["byte_2"], 14)
        self.assertIn("effective_mode", diagnostic["failed_checks"])
        self.assertTrue(diagnostic["disconnect_confirmed"])

    def test_ack_timeout_has_distinct_phase(self):
        diagnostic = {}
        with self.assertRaises(write.StateUncertain):
            self.run_step(WriteReplay(fail_at=3), diagnostic=diagnostic)
        self.assertEqual(diagnostic["phase"], "set_ack")
        self.assertFalse(diagnostic["ack_confirmed"])
        self.assertEqual(diagnostic["cause_type"], "RequestTimeout")
        self.assertNotIn("after", diagnostic)

    def test_partial_readback_survives_timeout(self):
        diagnostic = {}
        with self.assertRaises(write.StateUncertain):
            self.run_step(WriteReplay(fail_at=5), diagnostic=diagnostic)
        self.assertEqual(diagnostic["phase"], "after:86/8")
        self.assertEqual(list(diagnostic["after"]), ["86/6"])
        self.assertTrue(diagnostic["ack_confirmed"])

    def test_post_disconnect_verification_is_get_only(self):
        transport = WriteReplay(mode=15)
        with patch.object(write, "GrundfosPump", Pump):
            states = asyncio.run(
                write.verify_after_disconnect(
                    transport,
                    expected_source="NUC",
                    mode=15,
                )
            )
        self.assertEqual(states["86/8"]["byte_2"], 15)
        self.assertEqual(len(transport.requests), 3)
        self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))
        self.assertTrue(transport.disconnected)


if __name__ == "__main__":
    unittest.main()
