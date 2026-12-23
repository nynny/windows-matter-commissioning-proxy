# ManagerMatter 연동 계약 (실험 v1) 및 Copilot 구현 지시

## A. 실험 프로토콜과 원래 Homey 프로토콜 구분

현재 코드는 SHS의 기존 API를 호출하지 않는다. Windows BLE hardware 기능과 전송 계층을 분리해 실제 ManagerMatter/Android Proxy 소스가 있는 환경에서 연결할 수 있게 만든 초기 PoC다. 공식 Matter Commissioning Proxy Cluster 구현 또는 완전한 commissioner라고 주장하지 않는다.

1. 회사 Copilot으로 기존 Android 앱 / ManagerMatter 진입점과 인증부터 등록 결과까지 실제 메시지 스키마, 호출 순서, SDK 버전을 확보한다.
2. BLE, BTP handshake/fragmentation, PASE, NOC/Attestation, Wi-Fi credentials 중 어느 부분이 Android 앱 책임인지 반드시 확인한다.
3. Android가 raw GATT transport만 제공한다면 `NativeBle`를 재사용하고 `run_agent`/dispatcher를 기존 wire protocol로 대체한다. Android가 BTP/PASE까지 수행한다면 그 기능을 Windows로 이식하거나 SHS 쪽에 옮길 수 있는지 검토하고, 현재 raw GATT adapter만으로 충분하다고 가정하지 않는다.
4. 기존 API가 없다면 ManagerMatter에 인증된 WebSocket endpoint를 추가하고 아래 규격을 이용하는 GATT transport adapter를 실제 Matter SDK의 BLE abstraction에 연결한다. REST는 start/status/cancel/result 등 제어 용도로 분리하고 BLE indication은 비동기 이벤트로 처리한다.
5. C1/C2는 BTP handshake 및 BTP segment를 운반한다. raw Matter message를 보내지 않는다. BTP 분할, flow control, ACK, window, capability negotiation, timers는 기존 Commissioner에서 재사용한다. Windows에서는 ATT MTU를 강제로 Android처럼 요청하지 않고 현재 `client.mtu_size`를 읽는다. 초기 구현은 C1/C2 프레임을 각각 247B 이하로 제한한다. MTU 변화 시 `info`로 다시 읽고 write마다 재검증한다. 별도 동적 MTU event/고급 확장 규격은 후속 검증 대상이다.
6. 새로운 Fabric을 만들지 않는다. 이미 존재하는 SHS Fabric으로 기기가 등록된 뒤 Homey Device/Flow 등록을 검증한다.
7. 등록 완료 후 Windows Proxy 종료 → SHS의 direct IPv6 제어/상태 subscription 검증. Thread는 Border Router와 dataset 확보 후 후속 과제.

## B. 실험 WebSocket 규격 (본 프로젝트에서만 구현)

Windows agent → `ws[s]://<SHS_HOST>:8765/proxy` outbound 연결.
`Authorization: Bearer <random-shared-token>`. 상대 서버의 TLS 인증을 기본 사용. loopback 또는 명시적인 격리 lab mode 외 평문 원격 연결 거부. 토큰, setup PIN, Wi-Fi passphrase, keys, ciphertext/raw packet을 log하지 않는다.
Windows agent 한 개당 BLE link 한 개. WS 연결이 끊기면 BLE 연결을 정리하며 자동 재전송/재연결하지 않는다. 사용자가 다시 세션을 시작한다.

Agent -> SHS:
```json
{"type":"hello","version":1,"session":"SESSION","simulated":false,"operations":["scan","connect","info","subscribe","unsubscribe","write","read_c3","disconnect","ping"]}
```

SHS -> Agent:
```json
{"type":"request","session":"SESSION","id":"unique-1","op":"scan","args":{"seconds":8,"discriminator":939,"short":false}}
```

Agent -> SHS:
```json
{"type":"response","session":"SESSION","id":"unique-1","ok":true,"result":{"devices":[{"device_id":"example-address","name":"Matter device","rssi":-55,"discriminator":939,"vendor_id":65521,"product_id":32768,"additional_data":true}]}}
```

오류:
```json
{"type":"response","session":"SESSION","id":"unique-1","ok":false,"error":{"code":"not_connected","message":"Connect a discovered Matter device first."}}
```

BLE C2 수신 (비동기; write response보다 먼저 도착 가능):
```json
{"type":"event","session":"SESSION","seq":1,"event":"indication","data":{"data":"AAE="}}
```
위 base64는 형식 예시이며 실제 BTP 프레임이 아님.

| operation | args | 결과 |
|---|---|---|
| ping | {} | ready, simulated |
| scan | seconds 1–20, optional discriminator, short boolean | devices[] |
| connect | device_id (latest scan result) | att_mtu, max_write, c3_available, subscribed, device_id |
| info | {} | 현재 MTU 및 상태 |
| subscribe / unsubscribe | {} | 연결 정보 |
| write | data: one base64 BTP segment | bytes_written |
| read_c3 | {} | base64 additional data |
| disconnect | {} | disconnect 요청 상태 |

`disconnected` event: `{"reason":"ble_link_lost"}`. cleanup warning: `{"reason":"ble_disconnect_unconfirmed"}`. 이벤트 seq가 불연속이거나 출력 큐 overflow면 세션을 폐기. 동일 request ID를 재사용하지 않는다. 요청은 한 번에 하나를 원칙으로 하고 35초 timeout. SHS-side peer API는 40초 timeout으로 관리. BTP 타이머는 실제 규격/기존 SDK 로직에 맞추며 generic RPC timeout과 별도다.

실제 JS ManagerMatter 내부에 통합할 때 `shs/peer.py`의 호출 순서와 correlation/event routing을 TypeScript로 옮기거나 안전한 로컬 IPC를 구성한다. 이 예제는 Python 테스트용이며 상용 ManagerMatter 소스에 직접 drop-in 가능한 모듈이 아니다.

## C. 검증 단계

| 검사 | 현재 상태 / 기준 |
|---|---|
| Advertisement parser 및 short discriminator | 단위 테스트 |
| 인증, malformed data, session/ID/MTU | 단위 테스트 |
| WebSocket → virtual BLE → C2 → WebSocket | mock loopback test |
| VMware host-only TCP/TLS | 사용자 실기기 필요 |
| Windows 11 actual BLE scan/connect/subscribe | 사용자 실기기 필요 |
| Android ↔ SHS existing protocol mapping | 회사 소스 필요 |
| 실제 PASE/attestation/network commissioning | SHS adapter integration 필요 |
| Homey device 등록 및 Flow | 실제 등록 이후 검증 |
| SHS IPv6/mDNS direct control after proxy shutdown | VMware/WSL2 각각 검증 |
| ARM64 native run/sleep recovery | 실제 기기 필요 |

Windows BLE 기능을 별도 실행한 뒤 VMware와 WSL2를 차례대로 시험한다. BLE transport 테스트를 실제 Matter commissioning 성공으로 기록하지 않는다. 비암호화 테스트망에는 실제 setup code, network credentials를 보내지 않는다. 기존 Android 등록 경로는 변경하지 않고 회귀 테스트한다.
