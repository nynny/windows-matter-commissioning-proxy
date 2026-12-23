"""Reusable test-side client API for the experimental transport.

A real ManagerMatter transport adapter must supply BTP frames and consume indications.
This class deliberately does not emulate Homey's API or act as a commissioner.
"""
from __future__ import annotations
import asyncio
import json
import uuid
from collections.abc import Callable
from matter_proxy.protocol import VERSION
from matter_proxy.ble import ProxyError


class AgentPeer:
    def __init__(self, ws, on_event: Callable[[dict], None]):
        self.ws = ws
        self.on_event = on_event
        self.session = None
        self.simulated = None
        self.pending = {}
        self.reader = None
        self.lock = asyncio.Lock()
        self.last_seq = 0

    async def __aenter__(self):
        hello = json.loads(await asyncio.wait_for(self.ws.recv(), 10))
        if (not isinstance(hello, dict) or hello.get("type") != "hello" or
                hello.get("version") != VERSION or not isinstance(hello.get("session"), str) or
                type(hello.get("simulated")) is not bool):
            raise RuntimeError("Incompatible proxy handshake")
        self.session, self.simulated = hello["session"], hello["simulated"]
        self.reader = asyncio.create_task(self._read())
        return self

    async def _read(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if not isinstance(msg, dict) or msg.get("session") != self.session:
                    raise RuntimeError("Unexpected proxy session")
                if msg.get("type") == "event":
                    if msg.get("seq") != self.last_seq + 1:
                        raise RuntimeError("Event sequence gap")
                    self.last_seq = msg["seq"]
                    self.on_event(msg)
                elif msg.get("type") == "response":
                    f = self.pending.get(msg.get("id"))
                    if f is None or f.done():
                        raise RuntimeError("Unmatched response")
                    f.set_result(msg)
                else:
                    raise RuntimeError("Unexpected message")
        finally:
            for f in self.pending.values():
                if not f.done():
                    f.set_exception(ConnectionError("Proxy channel ended"))
            await self.ws.close()

    async def call(self, op, **args):
        async with self.lock:
            if not self.reader or self.reader.done():
                raise ConnectionError("Proxy isn't connected")
            rid = uuid.uuid4().hex
            f = asyncio.get_running_loop().create_future()
            self.pending[rid] = f
            try:
                await self.ws.send(json.dumps({"type": "request", "session": self.session,
                                               "id": rid, "op": op, "args": args}))
                response = await asyncio.wait_for(f, 40)
                if response.get("ok") is not True:
                    error = response.get("error", {})
                    raise ProxyError(error.get("code", "remote_error"), error.get("message", "Remote operation failed"))
                return response["result"]
            except (TimeoutError, asyncio.CancelledError):
                await self.ws.close(1011, "RPC interrupted")
                raise
            finally:
                self.pending.pop(rid, None)

    async def __aexit__(self, *exc):
        await self.ws.close()
        if self.reader:
            await asyncio.gather(self.reader, return_exceptions=True)
