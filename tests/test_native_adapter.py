"""Exercise Windows adapter against fake WinRT/Bleak objects (not a hardware test)."""
import asyncio
import sys
import types
import unittest
from unittest.mock import patch
from matter_proxy.ble import NativeBle, SERVICE, C1, C2, C3, ProxyError


class FakeScanner:
    def __init__(self, detection_callback, **kwargs):
        self.seen = detection_callback
    async def __aenter__(self):
        dev = types.SimpleNamespace(address="11:22:33:44:55:66", name="Test")
        adv = types.SimpleNamespace(service_data={SERVICE: bytes.fromhex("00ab03f1ff008001")},
                                    local_name="Test", rssi=-55)
        self.seen(dev, adv)
    async def __aexit__(self, *args):
        pass


class FakeClient:
    def __init__(self, dev, **kwargs):
        self.address = dev.address
        self.is_connected = False
        self.mtu_size = 40
        self.writes = []
        chars = [types.SimpleNamespace(uuid=C1, properties=["write"]),
                 types.SimpleNamespace(uuid=C2, properties=["indicate"]),
                 types.SimpleNamespace(uuid=C3, properties=["read"])]
        self.services = types.SimpleNamespace(get_service=lambda _: types.SimpleNamespace(characteristics=chars))
    async def connect(self):
        self.is_connected = True
    async def disconnect(self):
        self.is_connected = False
    async def start_notify(self, ch, callback, **kwargs):
        assert ch.uuid == C2 and kwargs["force_indicate"]
        self.callback = callback
    async def stop_notify(self, ch):
        assert ch.uuid == C2
    async def write_gatt_char(self, ch, value, response):
        assert ch.uuid == C1 and response
        self.writes.append(value)
        self.callback(ch, bytearray(value))
    async def read_gatt_char(self, ch):
        assert ch.uuid == C3
        return b"abc"


class NativeAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_fake_winrt_adapter(self):
        events = []
        fake = types.SimpleNamespace(BleakScanner=FakeScanner, BleakClient=FakeClient)
        with patch.dict(sys.modules, {"bleak":fake}), patch("matter_proxy.ble.platform.system", return_value="Windows"):
            a = NativeBle(lambda kind, data: events.append((kind, data)))
            rows = await a.scan(0, 3, True)
            self.assertEqual(rows[0]["discriminator"], 939)
            info = await a.connect(rows[0]["device_id"])
            self.assertEqual(info["max_write"], 37)
            await a.subscribe()
            await a.write(b"123")
            self.assertEqual(events[0], ("indication", {"data":"MTIz"}))
            self.assertEqual((await a.read_c3())["data"], "YWJj")
            with self.assertRaises(ProxyError):
                await a.write(b"x"*38)
            await a.unsubscribe()
            self.assertTrue((await a.disconnect())["disconnected"])
            self.assertIsNone(a.client)
