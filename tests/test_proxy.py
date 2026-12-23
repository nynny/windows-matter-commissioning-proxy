import asyncio
import base64
import unittest
from websockets.asyncio.server import serve
from websockets.exceptions import InvalidStatus
from matter_proxy.ble import MockBle, ProxyError, parse_advertisement, matches, decode_frame
from matter_proxy.protocol import Session, validate_endpoint, run_agent
from shs.peer import AgentPeer
from shs.test_server import authenticator, exercise


class ParsingTests(unittest.TestCase):
    def test_advertisement(self):
        ad = parse_advertisement(bytes.fromhex("00ab03f1ff008001"), "x", "plug", -40)
        self.assertEqual(ad.discriminator, 0x3AB)
        self.assertEqual(ad.vendor_id, 0xFFF1)
        self.assertEqual(ad.product_id, 0x8000)
        self.assertTrue(ad.additional_data)
        self.assertTrue(matches(ad, 3, True))
        self.assertFalse(matches(ad, 3, False))

    def test_bad_ads(self):
        for raw in (b"", bytes.fromhex("0100000000000000"), bytes.fromhex("0000100000000000")):
            self.assertIsNone(parse_advertisement(raw, "x", "x", 0))

    def test_bad_frames(self):
        for value in ("", "?", None, "A"*336):
            with self.assertRaises(ProxyError):
                decode_frame(value)
        self.assertEqual(decode_frame("AAE="), b"\x00\x01")

    def test_security(self):
        token = "x"*32
        validate_endpoint("ws://127.0.0.1:8765/proxy", token)
        validate_endpoint("wss://192.168.1.1/proxy", token)
        for url in ("http://localhost", "ws://192.168.1.1/proxy", "wss://a:b@host/proxy", "wss://host/proxy?token=secret"):
            with self.assertRaises(ValueError):
                validate_endpoint(url, token)
        with self.assertRaises(ValueError):
            validate_endpoint("ws://localhost:8765/proxy", "short")


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.backend = MockBle(lambda kind, data: self.events.append((kind, data)))
        self.session = Session(self.backend)
        self.i = 0

    async def rpc(self, op, **args):
        self.i += 1
        return await self.session.process({"type":"request", "session":self.session.id, "id":str(self.i), "op":op, "args":args})

    async def test_lifecycle_and_mtu(self):
        self.assertFalse((await self.rpc("connect", device_id="mock-001"))["ok"])
        self.assertEqual((await self.rpc("scan", seconds=1, discriminator=5, short=True))["result"]["devices"], [])
        devices = (await self.rpc("scan", seconds=1, discriminator=3, short=True))["result"]["devices"]
        self.assertEqual(len(devices), 1)
        self.assertTrue((await self.rpc("connect", device_id=devices[0]["device_id"]))["ok"])
        self.assertFalse((await self.rpc("write", data="AA=="))["ok"])
        await self.rpc("subscribe")
        self.assertEqual((await self.rpc("write", data=base64.b64encode(b"x"*21).decode()))["error"]["code"], "mtu_exceeded")
        await self.rpc("write", data="AA==")
        self.assertEqual(self.events, [("indication", {"data":"AA=="})])
        self.assertTrue((await self.rpc("read_c3"))["ok"])
        await self.rpc("disconnect")
        self.assertFalse(self.backend.connected)
        self.assertFalse((await self.rpc("info"))["ok"])

    async def test_validation_and_id(self):
        req = {"type":"request", "session":"wrong", "id":"1", "op":"ping"}
        self.assertEqual((await self.session.process(req))["error"]["code"], "invalid_session")
        req["session"] = self.session.id
        self.assertTrue((await self.session.process(req))["ok"])
        self.assertEqual((await self.session.process(req))["error"]["code"], "duplicate_id")
        self.i = 10
        self.assertFalse((await self.rpc("scan", seconds=0))["ok"])
        self.assertFalse((await self.rpc("scan", discriminator=16, short=True))["ok"])
        self.assertFalse((await self.rpc("read_arbitrary_attribute"))["ok"])


class NetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_end_to_end_mock(self):
        token = "test-token-" + "x"*32
        completed = asyncio.get_running_loop().create_future()
        events = []
        async def handler(ws):
            try:
                async with AgentPeer(ws, events.append) as peer:
                    result = await exercise(peer, log=lambda *_: None)
                    self.assertIn("diagnostic complete", result)
                    self.assertEqual(events[0]["data"]["data"], base64.b64encode(b"mock-ping").decode())
                completed.set_result(True)
            except BaseException as e:
                completed.set_exception(e)
        async with serve(handler, "127.0.0.1", 0, process_request=authenticator(token)) as server:
            port = server.sockets[0].getsockname()[1]
            url = f"ws://127.0.0.1:{port}/proxy"
            task = asyncio.create_task(run_agent(url, token, simulated=True, log=lambda *_: None))
            await asyncio.wait_for(completed, 5)
            await asyncio.wait_for(task, 5)

    async def test_wrong_token(self):
        async def handler(ws):
            self.fail("Unauthenticated connection reached handler")
        async with serve(handler, "127.0.0.1", 0, process_request=authenticator("a"*32)) as server:
            port = server.sockets[0].getsockname()[1]
            with self.assertRaises(InvalidStatus):
                await run_agent(f"ws://127.0.0.1:{port}/proxy", "b"*32, simulated=True, log=lambda *_: None)


if __name__ == "__main__":
    unittest.main()
