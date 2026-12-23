"""Matter-scoped BLE operations. BTP and PASE belong to the remote commissioner."""
from __future__ import annotations

import asyncio
import base64
import platform
from dataclasses import asdict, dataclass
from typing import Callable

SERVICE = "0000fff6-0000-1000-8000-00805f9b34fb"
C1 = "18ee2ef5-263d-4559-959f-4f9c429f9d11"
C2 = "18ee2ef5-263d-4559-959f-4f9c429f9d12"
C3 = "64630238-8772-45f2-b87d-748a83218f04"
MAX_FRAME = 247
Event = Callable[[str, dict], None]


class ProxyError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Advertisement:
    device_id: str
    name: str
    rssi: int
    discriminator: int
    vendor_id: int
    product_id: int
    additional_data: bool


def parse_advertisement(data: bytes, device_id: str, name: str, rssi: int) -> Advertisement | None:
    # CSA Matter Core: FFF6 service data, opcode, version+discriminator, VID, PID, flags.
    if len(data) < 8 or data[0] != 0 or data[2] & 0xF0:
        return None
    return Advertisement(device_id, name, rssi,
                         int.from_bytes(data[1:3], "little") & 0xFFF,
                         int.from_bytes(data[3:5], "little"),
                         int.from_bytes(data[5:7], "little"), bool(data[7] & 1))


def matches(device: Advertisement, discriminator: int | None, short: bool) -> bool:
    if discriminator is None:
        return True
    return (device.discriminator >> 8 if short else device.discriminator) == discriminator


def validate_discriminator(value: int | None, short: bool) -> None:
    if value is not None and (type(value) is not int or not 0 <= value <= (15 if short else 4095)):
        raise ProxyError("bad_discriminator", "Discriminator must be 0–15 (short) or 0–4095 (long).")


def decode_frame(value) -> bytes:
    if not isinstance(value, str) or len(value) > 4 * ((MAX_FRAME + 2) // 3):
        raise ProxyError("bad_frame", "Expected a base64 GATT frame of 1–247 bytes.")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise ProxyError("bad_frame", "Invalid base64 GATT frame.") from None
    if not 1 <= len(data) <= MAX_FRAME:
        raise ProxyError("bad_frame", "Expected 1–247 bytes.")
    return data


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class NativeBle:
    """Bleak uses Windows WinRT directly, not WSL/BlueZ. One selected device per session."""
    simulated = False

    def __init__(self, event: Event):
        self.event = event
        self.devices = {}
        self.client = None
        self.characteristics = {}
        self.subscribed = False

    async def scan(self, seconds: float, discriminator: int | None, short: bool) -> list[dict]:
        if platform.system() != "Windows":
            raise ProxyError("windows_required", "Use Windows 11 for real BLE or select simulation.")
        if self.client:
            raise ProxyError("busy", "Disconnect before scanning.")
        from bleak import BleakScanner
        candidates = {}
        def seen(dev, adv):
            # Core uses service data; some Windows devices omit the UUID list.
            raw = next((v for k, v in adv.service_data.items() if k.lower() == SERVICE), None)
            if raw is None:
                return
            info = parse_advertisement(raw, dev.address, (adv.local_name or dev.name or "Matter device")[:80], adv.rssi)
            if info and matches(info, discriminator, short):
                candidates[dev.address] = (dev, info)
        async with BleakScanner(detection_callback=seen, scanning_mode="active"):
            await asyncio.sleep(seconds)
        ranked = sorted(candidates.values(), key=lambda x: -x[1].rssi)[:32]
        self.devices = {dev.address: (dev, info) for dev, info in ranked}
        return [asdict(info) for _, info in ranked]

    def _connected(self):
        if not self.client or not self.client.is_connected:
            raise ProxyError("not_connected", "Connect a discovered Matter device first.")
        return self.client

    async def connect(self, device_id: str) -> dict:
        if self.client:
            raise ProxyError("busy", "Disconnect before connecting another device.")
        if device_id not in self.devices:
            raise ProxyError("not_discovered", "Choose a device from the latest scan.")
        from bleak import BleakClient
        dev, _ = self.devices[device_id]
        def lost(client):
            if self.client is client:
                self.client = None
                self.characteristics = {}
                self.subscribed = False
                self.event("disconnected", {"reason": "ble_link_lost"})
        client = BleakClient(dev, disconnected_callback=lost, timeout=20,
                            pair=False, winrt={"use_cached_services": False})
        self.client = client
        try:
            await client.connect()
            service = client.services.get_service(SERVICE)
            if not service:
                raise ProxyError("missing_service", "Matter FFF6 GATT service not found.")
            self.characteristics = {ch.uuid.lower(): ch for ch in service.characteristics}
            c1, c2 = self.characteristics.get(C1), self.characteristics.get(C2)
            if not c1 or not c2 or "write" not in c1.properties or "indicate" not in c2.properties:
                raise ProxyError("missing_characteristic", "Matter C1 Write / C2 Indicate not found.")
            return self.info()
        except BaseException:
            await self.disconnect()
            raise

    def info(self) -> dict:
        client = self._connected()
        mtu = client.mtu_size
        return {"device_id": client.address, "att_mtu": mtu, "max_write": min(MAX_FRAME, mtu - 3),
                "c3_available": C3 in self.characteristics, "subscribed": self.subscribed}

    async def subscribe(self):
        client = self._connected()
        if not self.subscribed:
            await client.start_notify(self.characteristics[C2],
                                      lambda _, data: self.event("indication", {"data": b64(bytes(data))}),
                                      force_indicate=True)
            self.subscribed = True
        return self.info()

    async def unsubscribe(self):
        client = self._connected()
        if self.subscribed:
            await client.stop_notify(self.characteristics[C2])
            self.subscribed = False
        return self.info()

    async def write(self, data: bytes):
        client = self._connected()
        if not self.subscribed:
            raise ProxyError("not_subscribed", "Subscribe to C2 before sending a BTP frame.")
        if not 1 <= len(data) <= min(MAX_FRAME, client.mtu_size - 3):
            raise ProxyError("mtu_exceeded", "Frame exceeds current ATT MTU; fragment at the commissioner.")
        await client.write_gatt_char(self.characteristics[C1], data, response=True)
        return {"bytes_written": len(data)}

    async def read_c3(self):
        client = self._connected()
        if C3 not in self.characteristics:
            raise ProxyError("missing_c3", "Optional Matter C3 characteristic not present.")
        return {"data": b64(bytes(await client.read_gatt_char(self.characteristics[C3])))}

    async def disconnect(self):
        client, self.client = self.client, None
        self.characteristics = {}
        self.subscribed = False
        confirmed = True
        if client is not None:
            try:
                await asyncio.wait_for(client.disconnect(), 8)
            except Exception:
                confirmed = False
                self.event("cleanup_warning", {"reason": "ble_disconnect_unconfirmed"})
        return {"disconnected": confirmed}


class MockBle:
    """Non-Matter echo fixture. Never use it as evidence of commissioning."""
    simulated = True

    def __init__(self, event: Event):
        self.event = event
        self.device = Advertisement("mock-001", "SIMULATED Matter device", -45, 0x3AB, 0xFFF1, 0x8000, True)
        self.found = False
        self.connected = False
        self.subscribed = False

    async def scan(self, seconds, discriminator, short):
        if self.connected:
            raise ProxyError("busy", "Disconnect before scanning.")
        await asyncio.sleep(min(seconds, .05))
        self.found = matches(self.device, discriminator, short)
        return [asdict(self.device)] if self.found else []

    async def connect(self, device_id):
        if self.connected:
            raise ProxyError("busy", "Already connected.")
        if not self.found or device_id != self.device.device_id:
            raise ProxyError("not_discovered", "Scan before connecting.")
        self.connected = True
        return self.info()

    def info(self):
        if not self.connected:
            raise ProxyError("not_connected", "Connect first.")
        return {"device_id": self.device.device_id, "att_mtu": 23, "max_write": 20,
                "c3_available": True, "subscribed": self.subscribed}

    async def subscribe(self):
        self.info()
        self.subscribed = True
        return self.info()

    async def unsubscribe(self):
        self.info()
        self.subscribed = False
        return self.info()

    async def write(self, data):
        self.info()
        if not self.subscribed:
            raise ProxyError("not_subscribed", "Subscribe first.")
        if not 1 <= len(data) <= 20:
            raise ProxyError("mtu_exceeded", "Mock ATT MTU is 23.")
        self.event("indication", {"data": b64(data)})
        return {"bytes_written": len(data)}

    async def read_c3(self):
        self.info()
        return {"data": b64(b"mock")}

    async def disconnect(self):
        self.connected = self.subscribed = False
        return {"disconnected": True}
