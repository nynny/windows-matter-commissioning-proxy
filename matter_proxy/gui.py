"""Win11 desktop diagnostics and remote BLE agent UI."""
from __future__ import annotations
import asyncio
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from .ble import MockBle, NativeBle, ProxyError, validate_discriminator
from .protocol import run_agent, validate_endpoint


class App:
    def __init__(self, root):
        self.root = root
        root.title("Windows Matter Commissioning Proxy · 0.1")
        root.geometry("940x710")
        root.minsize(800, 640)
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.messages = queue.Queue()
        self.task = None
        self.backend = None
        self.active = False
        self.connected = False
        self.closing = False
        self.sim = tk.BooleanVar(value=False)
        self.insecure = tk.BooleanVar(value=False)
        self.url = tk.StringVar(value="ws://127.0.0.1:8765/proxy")
        self.token = tk.StringVar(value=os.getenv("MATTER_PROXY_TOKEN", ""))
        self.ca = tk.StringVar()
        self.disc = tk.StringVar()
        self.short = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value="대기 · 실제 BLE 테스트 또는 SHS 전송 연결")
        self.mode = tk.StringVar(value="실제 Windows BLE")
        style = ttk.Style()
        style.configure("Heading.TLabel", font=("Segoe UI", 18, "bold"))
        style.configure("Status.TLabel", font=("Segoe UI", 11, "bold"))
        wrap = ttk.Frame(root, padding=18)
        wrap.pack(fill="both", expand=True)
        ttk.Label(wrap, text="Matter Commissioning Proxy", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(wrap, text="Windows 11 BLE  ↔  VMware / WSL2 SHS · GATT transport PoC").pack(anchor="w", pady=(4, 10))
        opts = ttk.Frame(wrap)
        opts.pack(fill="x")
        self.simcheck = ttk.Checkbutton(opts, text="시뮬레이션 (실제 Matter 아님)", variable=self.sim, command=self.reset_local)
        self.simcheck.pack(side="left")
        ttk.Label(opts, textvariable=self.status, style="Status.TLabel").pack(side="right")
        remote = ttk.LabelFrame(wrap, text=" SHS 연동 채널 · 실험 프로토콜 v1 ", padding=10)
        remote.pack(fill="x", pady=10)
        remote.columnconfigure(1, weight=1)
        for i, (label, var, hide) in enumerate([("WebSocket 주소", self.url, ""), ("인증 토큰", self.token, "*"),
                                               ("TLS CA 파일 (선택)", self.ca, "")]):
            ttk.Label(remote, text=label).grid(row=i, column=0, sticky="w", pady=3)
            ttk.Entry(remote, textvariable=var, show=hide).grid(row=i, column=1, columnspan=3, sticky="ew", padx=8)
        self.insecure_check = ttk.Checkbutton(remote, text="격리된 실험망에서만 비암호화 ws 허용", variable=self.insecure)
        self.insecure_check.grid(row=3, column=0, columnspan=2, sticky="w")
        self.start_btn = ttk.Button(remote, text="Proxy 시작", command=self.start_remote)
        self.start_btn.grid(row=3, column=2, padx=4)
        self.stop_btn = ttk.Button(remote, text="중지", command=self.stop, state="disabled")
        self.stop_btn.grid(row=3, column=3, padx=4)
        ttk.Label(remote, text="기존 Homey API가 아닙니다. 동봉 SHS 테스트 서버 또는 호환 어댑터가 필요합니다.").grid(row=4, column=0, columnspan=4, sticky="w", pady=(8,0))
        local = ttk.LabelFrame(wrap, text=" Windows BLE 진단 ", padding=10)
        local.pack(fill="both", expand=True)
        controls = ttk.Frame(local)
        controls.pack(fill="x")
        ttk.Label(controls, text="Discriminator (선택)").pack(side="left")
        ttk.Entry(controls, textvariable=self.disc, width=10).pack(side="left", padx=6)
        self.shortcheck = ttk.Checkbutton(controls, text="Short (0–15)", variable=self.short)
        self.shortcheck.pack(side="left")
        self.scan_btn = ttk.Button(controls, text="8초 검색", command=self.scan)
        self.scan_btn.pack(side="left", padx=6)
        self.connect_btn = ttk.Button(controls, text="선택 기기 GATT 테스트", command=self.connect, state="disabled")
        self.connect_btn.pack(side="left")
        self.disconnect_btn = ttk.Button(controls, text="BLE 연결 해제", command=self.disconnect, state="disabled")
        self.disconnect_btn.pack(side="right")
        cols = ("name", "address", "disc", "vid", "pid", "rssi")
        self.table = ttk.Treeview(local, columns=cols, show="headings", height=5, selectmode="browse")
        for col, title, width in zip(cols, ("기기", "주소 / ID", "Disc.", "VID", "PID", "RSSI"), (210, 165, 75, 75, 75, 65)):
            self.table.heading(col, text=title)
            self.table.column(col, width=width, minwidth=55)
        self.table.pack(fill="both", expand=True, pady=8)
        self.table.bind("<<TreeviewSelect>>", lambda _: self.refresh())
        ttk.Label(local, text="GATT 테스트는 연결/서비스 확인/C2 구독까지만 수행하며 실제 페어링하지 않습니다.").pack(anchor="w")
        logframe = ttk.LabelFrame(wrap, text=" 실행 로그 (패킷·비밀번호·토큰 제외) ", padding=8)
        logframe.pack(fill="both", expand=True, pady=(10,0))
        self.logbox = tk.Text(logframe, height=6, wrap="word", state="disabled", font=("Consolas", 10))
        self.logbox.pack(fill="both", expand=True)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self.poll)

    def log(self, message):
        self.messages.put(("log", message))

    def event(self, kind, data):
        self.log("BLE event: " + kind)
        if kind == "disconnected":
            self.messages.put(("connected", False))

    def refresh(self):
        self.scan_btn.configure(state="disabled" if self.active or self.connected else "normal")
        self.start_btn.configure(state="disabled" if self.active or self.connected else "normal")
        self.connect_btn.configure(state="normal" if not self.active and not self.connected and self.table.selection() else "disabled")
        self.disconnect_btn.configure(state="normal" if self.connected and not self.active else "disabled")
        self.simcheck.configure(state="disabled" if self.active or self.connected else "normal")
        self.stop_btn.configure(state="normal" if self.active else "disabled")

    def reset_local(self):
        self.backend = None
        self.table.delete(*self.table.get_children())
        self.refresh()

    def launch(self, operation, label):
        if self.active:
            return
        self.active = True
        self.status.set(label)
        self.refresh()
        async def run():
            self.task = asyncio.current_task()
            try:
                await operation()
            except asyncio.CancelledError:
                if self.backend:
                    await self.backend.disconnect()
                    self.messages.put(("connected", False))
                self.log("작업 취소 / 연결 정리")
            except ProxyError as e:
                self.log(f"{e.code}: {e}")
            except Exception as e:
                # Don't print exception details that might include credentials or packet contents.
                self.log(f"실패: {type(e).__name__}. Bluetooth / 주소 / 인증 / TLS 설정을 확인하세요.")
            finally:
                self.task = None
                self.messages.put(("done", None))
        asyncio.run_coroutine_threadsafe(run(), self.loop)

    def get_ble(self, simulated):
        if self.backend is None:
            self.backend = (MockBle if simulated else NativeBle)(self.event)
        return self.backend

    def scan(self):
        try:
            disc = int(self.disc.get().strip(), 0) if self.disc.get().strip().lower().startswith("0x") else (int(self.disc.get()) if self.disc.get().strip() else None)
            short = self.short.get()
            validate_discriminator(disc, short)
        except (ValueError, ProxyError) as e:
            messagebox.showerror("입력 확인", str(e))
            return
        simulated = self.sim.get()
        self.table.delete(*self.table.get_children())
        async def work():
            rows = await asyncio.wait_for(self.get_ble(simulated).scan(8, disc, short), 25)
            self.messages.put(("devices", rows))
            self.log(f"검색 완료: {len(rows)}개" + (" (시뮬레이션)" if simulated else ""))
        self.launch(work, "BLE 검색 중…")

    def connect(self):
        sel = self.table.selection()
        if not sel:
            return
        device_id = self.table.item(sel[0], "values")[1]
        simulated = self.sim.get()
        async def work():
            b = self.get_ble(simulated)
            try:
                info = await asyncio.wait_for(b.connect(device_id), 30)
                info = await asyncio.wait_for(b.subscribe(), 12)
                self.messages.put(("connected", True))
                self.log(f"GATT C1/C2 확인 · ATT MTU={info['att_mtu']} · C1 최대={info['max_write']} bytes · C2 구독")
            except BaseException:
                await b.disconnect()
                self.messages.put(("connected", False))
                raise
        self.launch(work, "GATT 연결 중…")

    def disconnect(self):
        async def work():
            if self.backend:
                await self.backend.disconnect()
            self.messages.put(("connected", False))
            self.log("BLE 연결 해제 요청 완료")
        self.launch(work, "연결 해제 중…")

    def start_remote(self):
        url, token, simulated, insecure, ca = self.url.get().strip(), self.token.get(), self.sim.get(), self.insecure.get(), self.ca.get().strip()
        try:
            validate_endpoint(url, token, insecure)
        except ValueError as e:
            messagebox.showerror("연결 설정 확인", str(e))
            return
        async def work():
            await run_agent(url, token, simulated=simulated, allow_insecure=insecure, ca_file=ca, log=self.log)
        self.launch(work, "Proxy 실행 중" + (" (시뮬레이션)" if simulated else ""))

    def stop(self):
        def cancel():
            if self.task and not self.task.done():
                self.task.cancel()
        self.loop.call_soon_threadsafe(cancel)

    def poll(self):
        try:
            while True:
                kind, data = self.messages.get_nowait()
                if kind == "log":
                    self.logbox.configure(state="normal")
                    self.logbox.insert("end", str(data) + "\n")
                    if int(self.logbox.index("end-1c").split(".")[0]) > 350:
                        self.logbox.delete("1.0", "51.0")
                    self.logbox.see("end")
                    self.logbox.configure(state="disabled")
                elif kind == "devices":
                    self.table.delete(*self.table.get_children())
                    for d in data:
                        self.table.insert("", "end", values=(d["name"], d["device_id"], d["discriminator"], f"{d['vendor_id']:04X}", f"{d['product_id']:04X}", d["rssi"]))
                elif kind == "connected":
                    self.connected = data
                elif kind == "done":
                    self.active = False
                    self.status.set("BLE 연결됨" if self.connected else "대기")
                self.refresh()
        except queue.Empty:
            pass
        if self.closing and not self.active:
            if self.connected:
                self.disconnect()
            else:
                self.loop.call_soon_threadsafe(self.loop.stop)
                self.root.destroy()
                return
        self.root.after(100, self.poll)

    def close(self):
        self.closing = True
        if self.active:
            self.stop()
        elif self.connected:
            self.disconnect()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()
