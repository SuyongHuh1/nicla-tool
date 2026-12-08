# Rollie Paw UNO 통합

## 차량팀 적용 순서

[ZIP 다운로드](https://github.com/SuyongHuh1/nicla-tool/archive/refs/heads/codex/v4-rollie-paw.zip) 후 압축을 푼다. Git을 쓰면 `git clone --branch codex/v4-rollie-paw https://github.com/SuyongHuh1/nicla-tool.git`으로 받는다.

1. **UNO R3** — [rollie_paw_uno.ino](rollie_paw_uno.ino)를 Arduino IDE에서 열고 **Arduino Uno**와 UNO 포트를 선택한다. 이동부 단독 검증은 이 스케치를 사용한다. 팀의 통합 스케치를 사용하는 차량에서는 모터 핀과 롤러 제어를 유지한 채 접근 정지 처리와 `publishTask()`를 비교해 반영한다. 롤러 동작은 팀의 기존 제어에 연결한다.
2. **Nicla Vision** — 기존 v4가 설치됐다면 [roller_drive.py](../../board_versions/v4/roller_drive.py)만 보드 루트에서 교체한다. 처음 설치할 때는 [v4 보드 폴더](../../board_versions/v4)의 `.py`, `labels.txt`, `.tflite`를 함께 복사한다. 장착 위치가 같으면 기존 `roller_calibration.json`을 사용한다. 카메라나 롤러 위치가 달라졌으면 [보정 절차](../../docs/v4/README.md#ui-열기)를 따라 다시 저장한다. 파일 복사 후 보드 USB 드라이브를 안전하게 추출하고 재시작한다.
3. **연결** — 기존 주행 링크는 Nicla TX(PB9, 보드의 SDA 표기) → UNO A0, GND ↔ GND, UART 9600이다. 영상과 작업 상태를 PC에서 함께 보려면 두 보드를 PC에 각각 USB로도 연결한다.

## 실시간 UI 실행

벤치 테스트에서는 모터 전원을 끈다. Arduino 시리얼 모니터를 닫고 저장소 루트에서 실행한다. 예시의 `COM4`는 Nicla, `COM5`는 UNO의 USB 포트다.

```powershell
py -m pip install -r tools/v3_stool_diagnostics/requirements.txt
py tools/v3_stool_diagnostics/viewer.py --list-ports
py tools/v3_stool_diagnostics/viewer.py --port COM4 --uno-port COM5 --attach --web-port 4173 --headless
```

[Rollie Paw 실시간 화면](http://127.0.0.1:4173/rollie-paw/iphone.html?live=1)을 연다. 감지 대상은 Nicla의 검출 결과다. 현재 작업은 UNO의 USB 로그에서 받아 표시한다. UNO 수거 단계에서 화면의 대상이 사라져도 작업 상태는 수거 중으로 유지된다.

| UI | UNO 상태 |
| --- | --- |
| 대기 | IDLE |
| 이동 / 정렬 / 정지 | APPROACH에서 실제 바퀴 출력에 따라 구분 |
| 수거 중 | PICK_SPINUP, PICK_PUSH, PICK_HOLD, PICK_RETURN |
| 재확인 | VERIFY |

기존 팀 스케치의 `[STATE]`와 `[VISION]` 로그도 읽을 수 있다. 기존 로그는 상태 전환 때만 나오므로 연결 직후 다음 상태 출력이 나올 때까지 대기할 수 있고, 이동·정렬은 수신 명령으로 표시한다. 통합 스케치는 `[TASK]`로 실제 바퀴 출력과 단계에 맞춘 작업을 변화 시점 및 250ms 간격으로 보낸다. 로그 전송은 PC 쪽 USB 시리얼이고 주행 명령은 기존 Nicla→UNO UART 배선을 사용한다. 일부 UNO는 USB 포트를 열 때 리셋될 수 있다.

## 모듈별 적용

- **비전** — `board_versions/v4/roller_drive.py`에서 추적 중인 분변이 기준선에 닿으면 좌우 정렬 검사보다 먼저 정지 `0`을 보낸다. 중앙에 들어온 상태에서 연속 확인하면 수거 준비 완료 `5`를 보낸다.
- **차량 이동** — [rollie_paw_uno.ino](rollie_paw_uno.ino)는 공유받은 UNO 코드에서 파생한 통합안이다. 접근 중 `0`이 오면 회전 펄스와 모터 시작 출력을 즉시 중단한다. 접근과 수거 단계 전체에서 Nicla 송신이 끊기면 바퀴를 정지한다. 수거 단계 진입은 기존처럼 UNO가 연속 `5`를 확인한 뒤 결정한다.
- **차량 롤러** — 차량 팀이 기존 하드웨어 제어에 수거 시퀀스를 연결한다. 통합안의 `roller(bool)`는 차량 팀이 제공한 이동부 전용 코드의 자리다. UI의 **수거 중**과 **재확인**은 UNO가 보고하는 작업 단계다. 현행 UART의 정지 값 `0`은 기준선 접촉과 미검출에 공통으로 쓰이므로 작업 표시만으로 수거 성공 여부를 판정할 수 없다.

차량 팀은 팀 브랜치에서 통합안을 비교해 적용한다. 적용 후에는 기준선 접근 중 정지, 수거 단계 전후 상태 표시, 통신 단절 시 정지를 실차에서 확인한다.
