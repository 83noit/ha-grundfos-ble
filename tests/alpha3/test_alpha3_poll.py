"""Offline replay of complete polling sessions and cleanup on failure."""

import asyncio
import importlib
from pathlib import Path
import unittest

from grundfos_ble import RequestTimeout
from grundfos_ble.genibus.telegram import Telegram

poll = importlib.import_module("custom_components.grundfos_ble.alpha3_poll")


def frames(filename):
    return [
        bytes.fromhex(line[2:])
        for line in Path(__file__).parent.joinpath("fixtures", filename).read_text().splitlines()
        if line.startswith(("> ", "< "))
    ]


identity = frames("capture-2026-12-03.hex")
telemetry = frames("capture-2026-12-03-telemetry.hex")
session = [identity[i] for i in (0, 1, 4, 5, 6, 7, 8, 9, 10, 11)] + telemetry


class Replay:
    def __init__(self, fail_at=None, connect_fail=False):
        self.connected = False
        self.disconnected = False
        self.requests = []
        self.fail_at = fail_at
        self.connect_fail = connect_fail

    async def connect(self):
        if self.connect_fail:
            raise RequestTimeout("synthetic connect failure")
        self.connected = True

    async def disconnect(self):
        self.disconnected = True
        self.connected = False

    async def request(self, telegram, **kwargs):
        index = len(self.requests)
        self.requests.append(telegram)
        if index == self.fail_at:
            raise RequestTimeout("synthetic timeout")
        assert telegram.encode() == session[index * 2]
        return Telegram.decode_reply(session[index * 2 + 1])


class PollTests(unittest.TestCase):
    def test_real_state_objects_in_app_snapshot(self):
        state_frames = frames("capture-2026-12-03-state.hex")

        class WithStates(Replay):
            async def request(self, telegram, **kwargs):
                index = len(self.requests)
                if index < 7:
                    return await super().request(telegram, **kwargs)
                self.requests.append(telegram)
                self.assert_request(telegram, index - 7)
                return Telegram.decode_reply(state_frames[(index - 7) * 2 + 1])

            def assert_request(self, telegram, index):
                assert telegram.encode() == state_frames[index * 2]

        transport = WithStates()
        result = asyncio.run(poll.read_snapshot(transport, include_states=True))
        self.assertEqual(result["control_mode_code"], 14)
        self.assertEqual(result["operation_mode_code"], 0)
        self.assertEqual(result["control_source_code"], 1)
        self.assertEqual(len(result["states"]), 3)
        self.assertEqual(len(transport.requests), 10)
        self.assertTrue(all(t.apdu.op == 0 for t in transport.requests))
        self.assertTrue(transport.disconnected)

    def test_replay_real_identity_and_telemetry(self):
        transport = Replay()
        result = asyncio.run(poll.read_snapshot(transport))
        self.assertAlmostEqual(result["flow_m3h"], 1.06410388, places=6)
        self.assertEqual(len(result), 7)
        self.assertEqual(len(transport.requests), 7)
        self.assertTrue(all(t.apdu.op == 0 for t in transport.requests))
        self.assertTrue(transport.disconnected)

    def test_second_object_timeout_discards_poll_and_disconnects(self):
        transport = Replay(fail_at=6)
        with self.assertRaises(RequestTimeout):
            asyncio.run(poll.read_snapshot(transport))
        self.assertTrue(transport.disconnected)

    def test_connect_failure_still_disconnects(self):
        transport = Replay(connect_fail=True)
        with self.assertRaises(RequestTimeout):
            asyncio.run(poll.read_snapshot(transport))
        self.assertTrue(transport.disconnected)
        self.assertEqual(transport.requests, [])

    def test_wrong_adapter_stops_before_requests(self):
        transport = Replay()
        transport.last_source = "wrong-adapter"
        with self.assertRaises(ValueError):
            asyncio.run(poll.read_snapshot(transport, expected_source="bonded-adapter"))
        self.assertTrue(transport.disconnected)
        self.assertEqual(transport.requests, [])

    def test_cancel_still_disconnects(self):
        async def run():
            transport = Replay()
            started = asyncio.Event()

            async def block():
                started.set()
                await asyncio.Event().wait()

            transport.connect = block
            task = asyncio.create_task(poll.read_snapshot(transport))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(transport.disconnected)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
