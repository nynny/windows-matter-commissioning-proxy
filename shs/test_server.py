"""Run alongside (not inside) SHS in VMware or WSL2. Tests the IP <-> WinRT BLE path."""
from __future__ import annotations
import argparse
import asyncio
import base64
import getpass
import hmac
import ipaddress
import os
import ssl
from http import HTTPStatus
from websockets.asyncio.server import serve
from matter_proxy.protocol import MAX_MESSAGE, validate_endpoint
from .peer import AgentPeer


def authenticator(token):
    def authenticate(conn, request):
        if request.path != "/proxy":
            return conn.respond(HTTPStatus.NOT_FOUND, "Not found")
        values = request.headers.get_all("Authorization")
        if len(values) != 1 or not hmac.compare_digest(values[0].encode(), ("Bearer " + token).encode()):
            return conn.respond(HTTPStatus.UNAUTHORIZED, "Unauthorized")
    return authenticate


async def exercise(peer, *, discriminator=None, short=False, connect_real=False, device_id=None, log=print):
    """Mock frames only go to MockBle. Real path stops at subscription."""
    pong = await peer.call("ping")
    log("Handshake / ping OK; " + ("SIMULATION" if peer.simulated else "REAL BLE"))
    if pong.get("simulated") != peer.simulated:
        raise RuntimeError("Mode flag mismatch")
    result = await peer.call("scan", seconds=8, discriminator=discriminator, short=short)
    devices = result["devices"]
    log(f"Scan OK: {len(devices)} Matter advertisements")
    for d in devices:
        log(f"  {d['device_id']} | {d['name']} | disc={d['discriminator']} | RSSI={d['rssi']}")
    if not devices:
        return "No matching devices. Put device into commissioning mode."
    if not peer.simulated and not connect_real:
        return "Scan-only complete. Use --connect-real with --device-id or a unique discriminator for GATT test."
    if device_id:
        target = next((d for d in devices if d["device_id"] == device_id), None)
    else:
        target = devices[0] if len(devices) == 1 else None
    if target is None:
        return "Multiple/unknown targets; specify exact --device-id or unique discriminator."
    if not peer.simulated and device_id is None and discriminator is None:
        return "Refusing to connect without explicit device_id or discriminator."
    try:
        info = await peer.call("connect", device_id=target["device_id"])
        log(f"GATT discovery OK: ATT MTU {info['att_mtu']}; max write {info['max_write']}")
        await peer.call("subscribe")
        log("C2 indication subscription OK")
        if peer.simulated:
            await peer.call("write", data=base64.b64encode(b"mock-ping").decode("ascii"))
            log("Mock write acknowledged (not Matter commissioning)")
        await peer.call("unsubscribe")
    finally:
        status = await peer.call("disconnect")
        if not status.get("disconnected"):
            raise RuntimeError("Disconnect not confirmed")
        log("Disconnect confirmed by adapter")
    return "Transport diagnostic complete. No real Matter commissioning was performed."


async def run_server(args, token):
    try:
        local = ipaddress.ip_address(args.host).is_loopback
    except ValueError:
        local = args.host == "localhost"
    tls = None
    if args.cert or args.key:
        if not (args.cert and args.key):
            raise ValueError("Both --cert and --key are required.")
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(args.cert, args.key)
    elif not local and not args.allow_insecure_lab:
        raise ValueError("Non-loopback binding requires TLS or isolated lab opt-in.")
    validate_endpoint("ws://localhost:8765/proxy", token)
    lock = asyncio.Lock()
    async def handler(ws):
        if lock.locked():
            await ws.close(1013, "One agent at a time")
            return
        async with lock:
            events = asyncio.Queue(maxsize=256)
            def on_event(event):
                if event["event"] == "indication":
                    print("Received C2 indication (payload omitted)")
                    events.put_nowait(event)
                else:
                    print("Event:", event["event"])
            try:
                async with AgentPeer(ws, on_event) as peer:
                    result = await exercise(peer, discriminator=args.discriminator, short=args.short,
                                            connect_real=args.connect_real, device_id=args.device_id)
                    if peer.simulated and "diagnostic complete" in result:
                        evt = await asyncio.wait_for(events.get(), 3)
                        assert base64.b64decode(evt["data"]["data"]) == b"mock-ping"
                        print("Mock C2 payload verified.")
                    print(result)
            except Exception as e:
                print("Transport diagnostic failed:", type(e).__name__)
                await ws.close()
    async with serve(handler, args.host, args.port, ssl=tls, process_request=authenticator(token),
                     max_size=MAX_MESSAGE, ping_interval=15, ping_timeout=15):
        print(f"Test server listening on {args.host}:{args.port}/proxy ({'TLS' if tls else 'plaintext lab'})")
        if not local and not tls:
            print("WARNING: isolated private lab only; do not expose to LAN/internet or use production credentials.")
        await asyncio.Future()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--cert")
    p.add_argument("--key")
    p.add_argument("--allow-insecure-lab", action="store_true")
    p.add_argument("--discriminator", type=lambda s: int(s, 0))
    p.add_argument("--short", action="store_true")
    p.add_argument("--connect-real", action="store_true")
    p.add_argument("--device-id")
    a = p.parse_args()
    token = os.getenv("MATTER_PROXY_TOKEN") or getpass.getpass("Proxy token: ")
    try:
        asyncio.run(run_server(a, token))
    except KeyboardInterrupt:
        print("Stopped.")
    except (ValueError, OSError) as e:
        p.exit(1, f"Configuration failed: {type(e).__name__}. Check token, TLS and bind address.\n")


if __name__ == "__main__":
    main()
