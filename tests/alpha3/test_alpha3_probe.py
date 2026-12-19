"""Offline tests of the read-only probe; all replies are synthetic."""

import asyncio
import unittest

from custom_components.grundfos_ble.alpha3_probe import (
    GROUPS,
    PROBES,
    ProbeSpec,
    describe_reply,
    probe_objects,
    probe_request,
    select,
)
from grundfos_ble import ProtocolError, RequestTimeout
from grundfos_ble.genibus.apdu import Apdu, Operation
from grundfos_ble.genibus.objects import ObjectHeader, ObjectRef
from grundfos_ble.genibus.telegram import SD_ERROR, Telegram


def reply(apdu: Apdu, sd=0x24) -> bytes:
    return Telegram(sd, 0xF8, 0xE7, (apdu,)).encode()


def ok_frame(object_type, version, data):
    header = ObjectHeader(0, object_type, version, len(data)).encode()
    return reply(Apdu(10, 0, header + data))


class ProbeTransport:
    """Mimics BleTransport.request: SD_ERROR frames raise ProtocolError."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.is_connected = True

    async def request(self, telegram, **kwargs):
        self.requests.append(telegram)
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            self.is_connected = False
            raise item
        parsed = Telegram.decode_reply(item)
        if parsed.sd == SD_ERROR:
            raise ProtocolError("the pump sent an error reply", item)
        return parsed


def run(coro):
    return asyncio.run(coro)


class AllowlistTests(unittest.TestCase):
    def test_every_request_is_a_plain_get_of_its_reference(self):
        for spec in PROBES:
            request = probe_request(spec)
            self.assertEqual(request.apdu.op, Operation.GET)
            self.assertEqual(request.apdu.data_class, 10)
            self.assertEqual(request.apdu.data, spec.ref.to_bytes())

    def test_no_mode_or_state_object_is_probed_twice(self):
        refs = [spec.ref for spec in PROBES]
        self.assertEqual(len(refs), len(set(refs)))
        # State objects already have their own capture path.
        for state in (ObjectRef(86, 6), ObjectRef(86, 8), ObjectRef(86, 10)):
            self.assertNotIn(state, refs)

    def test_foreign_spec_is_refused(self):
        with self.assertRaises(ValueError):
            probe_request(ProbeSpec("evil", ObjectRef(86, 6), "x", "y"))
        with self.assertRaises(ValueError):
            probe_request(ProbeSpec(PROBES[0].key, PROBES[0].ref, "x", "copy"))

    def test_selection(self):
        self.assertEqual(select(), PROBES)
        self.assertEqual({s.group for s in select(groups=["limits"])}, {"limits"})
        self.assertEqual([s.key for s in select(keys=["energy"])], ["energy"])
        self.assertIn("faults", GROUPS)
        with self.assertRaises(ValueError):
            select(keys=["nope"])
        with self.assertRaises(ValueError):
            select(groups=["nope"])


class DescribeTests(unittest.TestCase):
    def decode(self, frame):
        return describe_reply(Telegram.decode_reply(frame))

    def test_ok_object_is_kept_raw(self):
        result = self.decode(ok_frame(301, 1, bytes.fromhex("3f800000aabbccdd")))
        self.assertEqual(
            result,
            {
                "outcome": "ok",
                "type": 301,
                "version": 1,
                "size": 8,
                "data_hex": "3f800000aabbccdd",
            },
        )

    def test_bare_failure_status_like_the_real_alpha2_object(self):
        # The pump answered 5d 01 22 with a bare status 04 (captured 2026-12-03).
        result = self.decode(reply(Apdu(10, 0, b"\x04")))
        self.assertEqual(result["outcome"], "object_status")
        self.assertEqual(result["status"], 4)

    def test_nack_is_described_not_raised(self):
        result = self.decode(reply(Apdu(10, 2, b"")))
        self.assertEqual((result["outcome"], result["ack"]), ("nack", 2))

    def test_wrong_class_is_an_error(self):
        with self.assertRaises(ProtocolError):
            self.decode(reply(Apdu(2, 0, b"\x00")))


class ProbeRunTests(unittest.TestCase):
    def test_answers_of_every_kind_are_recorded_and_run_continues(self):
        specs = select(keys=["limits_constant_pressure", "alarms", "energy", "autonight"])
        transport = ProbeTransport(
            [
                ok_frame(301, 1, bytes(28)),
                reply(Apdu(10, 0, b"\x04")),
                reply(Apdu(10, 0, b"\x00"), sd=SD_ERROR),
                ok_frame(333, 1, b"\x01"),
            ]
        )
        results = run(probe_objects(transport, specs))
        self.assertEqual(
            [results[s.key]["outcome"] for s in specs],
            ["ok", "object_status", "error_reply", "ok"],
        )
        self.assertEqual(len(transport.requests), 4)
        self.assertTrue(all(r.apdu.op == Operation.GET for r in transport.requests))

    def test_timeout_stops_without_further_requests(self):
        specs = select(groups=["limits"])
        transport = ProbeTransport([ok_frame(301, 1, bytes(28)), RequestTimeout("synthetic")])
        results = run(probe_objects(transport, specs))
        self.assertEqual(len(transport.requests), 2)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[specs[1].key]["outcome"], "stopped")
        self.assertEqual(results[specs[1].key]["error_type"], "RequestTimeout")

    def test_framing_error_stops(self):
        specs = select(groups=["limits"])
        transport = ProbeTransport([ProtocolError("garbled", b"\x00\x01")])
        # A garbled frame is not an SD_ERROR answer, so ambiguity ends the run.
        transport.is_connected = True
        results = run(probe_objects(transport, specs))
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(results[specs[0].key]["outcome"], "stopped")

    def test_two_objects_in_one_reply_stop_the_run(self):
        header = ObjectHeader(0, 301, 1, 1).encode() + b"\x01"
        transport = ProbeTransport([reply(Apdu(10, 0, header + header))] * 3)
        specs = select(groups=["limits"])
        results = run(probe_objects(transport, specs))
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(results[specs[0].key]["outcome"], "stopped")

    def test_disconnected_transport_sends_nothing(self):
        transport = ProbeTransport([])
        transport.is_connected = False
        self.assertEqual(run(probe_objects(transport, PROBES)), {})
        self.assertEqual(transport.requests, [])

    def test_no_secrets_or_free_text_in_results(self):
        transport = ProbeTransport([ProtocolError("addr AA:BB:CC:DD:EE:FF", b"\x00")])
        results = run(probe_objects(transport, select(keys=["energy"])))
        self.assertNotIn("AA:BB:CC", repr(results))


if __name__ == "__main__":
    unittest.main()
