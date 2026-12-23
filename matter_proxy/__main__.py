import argparse
import asyncio
import getpass
import json
import os

from .ble import MockBle, NativeBle, validate_discriminator
from .protocol import run_agent


def main():
    p = argparse.ArgumentParser(description="Windows Matter BLE commissioning transport (experimental)")
    sub = p.add_subparsers(dest="command")
    scan = sub.add_parser("scan", help="Scan Matter FFF6 advertisements")
    scan.add_argument("--seconds", type=int, default=8, choices=range(1, 21), metavar="1-20")
    scan.add_argument("--discriminator", type=lambda s: int(s, 0))
    scan.add_argument("--short", action="store_true")
    scan.add_argument("--mock", action="store_true")
    agent = sub.add_parser("agent", help="Connect outbound to the SHS test/adapter endpoint")
    agent.add_argument("--url", required=True)
    agent.add_argument("--mock", action="store_true")
    agent.add_argument("--allow-insecure-lab", action="store_true")
    agent.add_argument("--ca-file")
    sub.add_parser("gui", help="Open Windows desktop app")
    a = p.parse_args()
    if a.command in (None, "gui"):
        from .gui import main as gui_main
        gui_main()
        return
    try:
        if a.command == "scan":
            validate_discriminator(a.discriminator, a.short)
            async def scan_devices():
                b = (MockBle if a.mock else NativeBle)(lambda *_: None)
                return await b.scan(a.seconds, a.discriminator, a.short)
            print(json.dumps({"simulated": a.mock, "devices": asyncio.run(scan_devices())}, ensure_ascii=False, indent=2))
        elif a.command == "agent":
            token = os.getenv("MATTER_PROXY_TOKEN") or getpass.getpass("Proxy token: ")
            asyncio.run(run_agent(a.url, token, simulated=a.mock, allow_insecure=a.allow_insecure_lab, ca_file=a.ca_file))
    except KeyboardInterrupt:
        print("Stopped.")
    except Exception as e:
        # Avoid dumping URL, secrets and packet contents.
        p.exit(1, f"Operation failed: {type(e).__name__}. Check Bluetooth, endpoint, TLS and token.\n")


if __name__ == "__main__":
    main()
