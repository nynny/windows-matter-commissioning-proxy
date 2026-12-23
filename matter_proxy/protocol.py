"""Experimental JSON-RPC-like transport; not an official Homey protocol."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import ssl
import uuid
from urllib.parse import urlsplit

from .ble import NativeBle, MockBle, ProxyError, decode_frame, validate_discriminator

VERSION = 1
MAX_MESSAGE = 16_384
OPS = ("scan", "connect", "info", "subscribe", "unsubscribe", "write", "read_c3", "disconnect", "ping")


def validate_endpoint(url: str, token: str, allow_insecure: bool = False) -> None:
    u = urlsplit(url)
    if u.scheme not in ("ws", "wss") or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError("Use ws://host:port/path or wss://host:port/path without credentials/query.")
    _ = u.port  # validate
    try:
        loopback = ipaddress.ip_address(u.hostname).is_loopback
    except ValueError:
        loopback = u.hostname == "localhost"
    if u.scheme == "ws" and not loopback and not allow_insecure:
        raise ValueError("Remote endpoints require wss:// or explicit isolated-lab opt-in.")
    if len(token) < 24 or len(token) > 512 or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError("Use a random token of 24–512 printable ASCII characters (no spaces).")


class Session:
    """Serial GATT dispatcher with strictly scoped operations; no payload logging."""
    def __init__(self, backend):
        self.backend = backend
        self.id = uuid.uuid4().hex
        self.lock = asyncio.Lock()
        self.seen = set()

    def hello(self):
        return {"type": "hello", "version": VERSION, "session": self.id,
                "simulated": self.backend.simulated, "operations": list(OPS)}

    async def process(self, request):
        rid = request.get("id") if isinstance(request, dict) else None
        response = {"type": "response", "session": self.id, "id": rid if isinstance(rid, str) else None}
        try:
            if not isinstance(request, dict) or request.get("type") != "request" or request.get("session") != self.id:
                raise ProxyError("invalid_session", "Invalid request type or session.")
            if not isinstance(rid, str) or not 1 <= len(rid) <= 80:
                raise ProxyError("invalid_id", "Request id must be a nonempty string up to 80 characters.")
            if rid in self.seen:
                raise ProxyError("duplicate_id", "Request id was already used.")
            if len(self.seen) >= 100_000:
                raise ProxyError("session_limit", "Start a fresh session.")
            self.seen.add(rid)
            op, args = request.get("op"), request.get("args", {})
            if op not in OPS or not isinstance(args, dict):
                raise ProxyError("invalid_operation", "Unknown operation or invalid arguments.")
            async with self.lock:
                try:
                    result = await asyncio.wait_for(self.dispatch(op, args), 35)
                except TimeoutError:
                    await self.backend.disconnect()
                    raise ProxyError("timeout", "Operation timed out; link closed.") from None
            return {**response, "ok": True, "result": result}
        except ProxyError as e:
            return {**response, "ok": False, "error": {"code": e.code, "message": str(e)}}
        except asyncio.CancelledError:
            raise
        except Exception:
            await self.backend.disconnect()
            return {**response, "ok": False, "error": {"code": "ble_error", "message": "BLE operation failed; link closed. Check Bluetooth and device pairing mode."}}

    async def dispatch(self, op, args):
        b = self.backend
        if op == "scan":
            seconds, disc, short = args.get("seconds", 8), args.get("discriminator"), args.get("short", False)
            if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 1 <= seconds <= 20 or type(short) is not bool:
                raise ProxyError("invalid_scan", "Scan duration must be 1–20 seconds; short is a boolean.")
            validate_discriminator(disc, short)
            return {"devices": await b.scan(seconds, disc, short)}
        if op == "connect":
            device = args.get("device_id")
            if not isinstance(device, str) or not 1 <= len(device) <= 128:
                raise ProxyError("invalid_device", "A scan result device_id is required.")
            return await b.connect(device)
        if op == "write":
            return await b.write(decode_frame(args.get("data")))
        if op == "info":
            return b.info()
        if op == "ping":
            return {"ready": True, "simulated": b.simulated}
        return await getattr(b, op)()


async def run_agent(url, token, *, simulated=False, allow_insecure=False, ca_file=None, log=print):
    """One outbound connection, no silent replay/reconnect of commissioning frames."""
    from websockets.asyncio.client import connect
    validate_endpoint(url, token, allow_insecure)
    kwargs = {}
    if url.startswith("wss:"):
        kwargs["ssl"] = ssl.create_default_context(cafile=ca_file or None)
    if allow_insecure and url.startswith("ws:"):
        log("WARNING: unencrypted lab connection. No production credentials.")
    queue = asyncio.Queue(maxsize=256)
    overflow = asyncio.Event()
    seq = 0
    session = None
    def event(kind, data):
        nonlocal seq
        seq += 1
        try:
            queue.put_nowait({"type": "event", "session": session.id, "seq": seq,
                             "event": kind, "data": data})
        except asyncio.QueueFull:
            overflow.set()
    backend = (MockBle if simulated else NativeBle)(event)
    session = Session(backend)
    try:
        async with connect(url, additional_headers={"Authorization": "Bearer " + token},
                           max_size=MAX_MESSAGE, open_timeout=10, close_timeout=5,
                           ping_interval=15, ping_timeout=15, proxy=None, **kwargs) as ws:
            await ws.send(json.dumps(session.hello()))
            log("Connected to SHS test/adapter channel; waiting for commissioning transport requests." +
                (" SIMULATION ONLY." if simulated else ""))
            async def sender():
                while True:
                    item = await queue.get()
                    await ws.send(json.dumps(item, separators=(",", ":")))
                    if item["type"] == "event":
                        log("BLE event: " + item["event"])
            async def receiver():
                async for raw in ws:
                    try:
                        request = json.loads(raw)
                    except (ValueError, TypeError):
                        await ws.close(1003, "Invalid JSON")
                        return
                    response = await session.process(request)
                    await queue.put(response)
                    op = request.get("op") if isinstance(request, dict) else None
                    log(f"{op if op in OPS else 'invalid'}: {'OK' if response['ok'] else response['error']['code']}")
            tasks = [asyncio.create_task(fn()) for fn in (sender, receiver, overflow.wait)]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if overflow.is_set():
                    await ws.close(1011, "Event queue overflow")
                    raise RuntimeError("Event queue overflow; session aborted, do not replay frames.")
                for task in done:
                    task.result()
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await backend.disconnect()
        log("Session closed; BLE cleanup requested.")
