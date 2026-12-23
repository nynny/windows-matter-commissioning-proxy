# Windows Native Matter Commissioning Proxy — v0.1.0

Windows 11 노트북의 내장 Bluetooth LE를 사용하여 VMware 또는 WSL2/Docker에 있는 Matter Commissioner에 원격 GATT 전송 기능을 제공하는 독립형 PoC입니다.

**중요:** 기존 Homey SHS의 Android Proxy / ManagerMatter 소스를 확인하지 못했습니다. 이 버전은 실제 Windows BLE 어댑터와 신규 실험용 WebSocket 프로토콜, SHS 측 전송 테스트 서버를 구현합니다. 기존 Homey 모바일 앱과 wire protocol이 호환된다고 가정하지 않습니다. Matter BTP/PASE/CASE, Fabric, NOC, Wi-Fi/Thread 자격 증명 처리 및 실제 등록은 SHS Commissioner가 담당해야 합니다. Homey 기기 등록 성공은 아직 검증하지 않았습니다.

```mermaid
flowchart LR
  D[Matter Device] <-->|BLE GATT FFF6 C1/C2/C3| W[Windows 11 Proxy]
  W <-->|Authenticated WebSocket v1| A[SHS transport adapter]
  A <-->|Requires actual SDK integration| M[ManagerMatter / Commissioner]
  M <-->|After provisioning IPv6 / DNS-SD| D
```

## 1. Windows 11에서 실행

Python 3.12 Windows 설치 시 Python Launcher 및 Tcl/Tk를 포함합니다. Windows Bluetooth를 켜고 테스트 기기를 제조사 안내대로 commissioning 모드에 둡니다. 기존 등록 기기의 초기화는 기존 연결을 제거할 수 있으므로 테스트 전용 기기를 사용하세요.

PowerShell에서 저장소 폴더로 이동한 뒤:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m matter_proxy gui
```

또는 `scripts\start.ps1`을 실행합니다. 조직의 PowerShell 실행 정책을 변경하지 말고, 스크립트 실행이 제한되어 있으면 위 명령을 직접 입력하세요.

- **실제 BLE:** 시뮬레이션 체크 해제 → 8초 검색 → Matter 장치 선택 → GATT 테스트. FFF6 service data에서 12-bit discriminator, VID/PID, RSSI를 읽습니다. C1 Write·C2 Indicate 확인, ATT MTU 보고, C2 구독까지만 수행합니다. 실제 등록이나 임의 BTP 프레임을 전송하지 않습니다.
- **시뮬레이션:** 체크 후 검색/연결 테스트. 가짜 장치로 UI와 네트워크만 검사합니다.
- **Proxy 시작:** WebSocket 주소, 별도로 생성한 공유 토큰과 TLS CA(선택)를 입력 → 연결. 이 앱은 Windows에서 서버 방향으로 접속합니다. SHS 테스트 서버 또는 맞춤 어댑터가 요청을 보내야 합니다.

CLI도 제공합니다.

```powershell
.\.venv\Scripts\python.exe -m matter_proxy scan --seconds 8
.\.venv\Scripts\python.exe -m matter_proxy scan --discriminator 0x3ab
.\.venv\Scripts\python.exe -m matter_proxy agent --url wss://shs-lab.example:8765/proxy --ca-file ca.crt
```

## 2. VMware SHS 환경 테스트 (우선 진행)

SHS가 동작하는 Linux VM에 저장소 복사본을 넣되 기존 SHS/Docker 컨테이너를 수정하지 않습니다. VM에서 별도 테스트 서버를 실행해 Windows와의 네트워크/BLE 경로를 먼저 검증합니다. Linux에서는 bleak가 설치되지 않으며 Bluetooth가 필요 없습니다.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))'
# 별도로 생성한 토큰을 다음 서버 실행 시 숨김 입력하고 Windows GUI에도 같은 값 입력
.venv/bin/python -m shs.test_server --host 0.0.0.0 --port 8765 --cert server.crt --key server.key
```

TLS 서버 인증서에는 Windows에서 접속할 IP 또는 DNS 이름이 SAN으로 포함되어야 합니다. Windows GUI에는 인증서를 발급한 CA 파일을 넣습니다. 인증서 검증을 끄지 않습니다. VM의 IP는 `ip -brief addr`로 확인합니다. Windows에서 `Test-NetConnection <VM_IP> -Port 8765`로 TCP 연결을 확인한 후 `wss://<VM_IP>:8765/proxy`를 입력합니다.

TLS 준비 전의 **격리된 VMware host-only 실험망**에서만, 실험 전용 토큰 및 데이터로 다음 단기 테스트를 할 수 있습니다. LAN/인터넷에 노출하지 말고 실험 뒤 토큰을 폐기하세요. VMware VM에 NAT/bridged 네트워크가 추가되어 있다면 해당 인터페이스에 노출되지 않도록 host-only IP에 bind합니다.

```bash
.venv/bin/python -m shs.test_server --host <VM_HOST_ONLY_IP> --port 8765 --allow-insecure-lab
```

Windows GUI에서 `ws://<VM_HOST_ONLY_IP>:8765/proxy` 및 실험망 체크를 선택합니다.
1. 시뮬레이션으로 시작 → ping, scan, connect, C2 subscribe, mock C1 write, C2 echo, disconnect를 VM 로그에서 확인.
2. 시뮬레이션 해제 → 다시 시작 → 실제 Matter advertisement 조회 확인 (기본 scan-only).
3. 실제 기기의 discriminator를 확인한 후 서버를 중단하고 재실행:

```bash
.venv/bin/python -m shs.test_server --host <VM_HOST_ONLY_IP> --port 8765 --allow-insecure-lab --connect-real --discriminator 0x3ab
```

위 discriminator는 예시입니다. 실제 장치의 값을 입력합니다. 여러 장치와 일치하면 `--device-id <SCAN_RESULT>`까지 지정합니다. 실제 기기에 arbitrary write를 하지 않습니다. C1/C2 확인·구독·구독 해제까지만 수행합니다.

## 3. WSL2 + Docker 대상 환경

동일한 테스트 서버를 WSL2 배포판에서 실행합니다. Windows → WSL2 TCP 경로부터 검증한 후 ManagerMatter 어댑터를 추가합니다.
- WSL2 mirrored / localhost forwarding 사용 가능 시 먼저 Linux loopback에 서버 바인딩: `python -m shs.test_server --host 127.0.0.1`. Windows GUI에 `ws://127.0.0.1:8765/proxy`. 실패하면 현재 네트워크 모드와 포트 전달을 점검합니다.
- SHS Docker 컨테이너에 어댑터를 넣을 때는 컨테이너 listen 주소, 호스트 포트 publish, 방화벽, Windows 접근 방향을 점검합니다. SHS의 기존 포트 대신 별도 검증 포트 8765를 사용하고 필요한 인터페이스에만 노출합니다.
- Windows host BLE는 WinRT에서 동작합니다. Linux BlueZ, USB/IP 또는 외장 BT 동글을 요구하지 않습니다.
- 페어링 완료 후에는 SHS→Matter device IPv6, mDNS/DNS-SD, multicast, Thread Border Router 접근이 별도로 필요합니다.

## 4. Windows 실행 파일

`scripts\build.ps1`은 Windows에서 unit test 후 PyInstaller로 `dist\MatterProxy\MatterProxy.exe` (onedir 레이아웃)를 생성합니다. 해당 폴더 전체를 보관합니다. GitHub Actions는 Windows x64 runner에서 테스트 및 executable artifact를 만들도록 준비했습니다. 이 문서를 작성한 Linux 실행환경에서는 Windows 실제 바이너리 빌드/하드웨어 검증을 하지 못했습니다. ARM64 Python 및 PyWinRT wheel/패키징 호환성도 추가 검증이 필요합니다.

## 5. 구조 및 검증

| 경로 | 역할 |
|---|---|
| `matter_proxy/ble.py` | native WinRT BLE (Bleak/PyWinRT), FFF6/C1/C2/C3, mock fixture |
| `matter_proxy/protocol.py` | 인증된 outbound WS, session/request ID, args 검증, 순차 GATT, indication, MTU, timeout/cleanup |
| `matter_proxy/gui.py` | Windows 데스크톱 GUI, 로컬 진단 및 원격 agent |
| `matter_proxy/__main__.py` | CLI |
| `shs/peer.py` | SHS 측 실험 프로토콜 client 클래스, 비동기 indication 처리 |
| `shs/test_server.py` | 독립 VMware/WSL2 테스트 엔드포인트 (Homey plugin 아님) |
| `tests/test_proxy.py` | parser/security/session/loopback/mock/인증 오류 테스트 |
| `docs/INTEGRATION.md` | 실제 ManagerMatter 연동 지점, 메시지 규격 및 회사 Copilot 지시 |

```bash
python -m unittest discover -s tests -v
```

구현 범위: native BLE 어댑터, 기본 진단 UI, 양방향 GATT 프레임 전송, timeout 및 연결 정리, 인증 서버, 모의 시험.
미검증: Windows BT 실기기, 실제 SHS wire protocol, 실제 BTP/PASE/CASE, 기기 등록, IPv6 제어, ARM64, Thread.

## 6. 참고

- CSA Matter 1.2 Core Specification: https://csa-iot.org/wp-content/uploads/2023/10/Matter-1.2-Core-Specification.pdf
- Matter SDK: https://github.com/project-chip/connectedhomeip
- Bleak Windows/WinRT backend: https://bleak.readthedocs.io/en/latest/backends/windows.html
- Microsoft GATT client: https://learn.microsoft.com/windows/uwp/devices-sensors/gatt-client
- Microsoft WSL networking: https://learn.microsoft.com/windows/wsl/networking
