# Rollie Paw v4

팀의 Nicla Vision v3 보드 프로그램과 기존 분변 FOMO 모델을 바탕으로 롤러 접근 판단을 추가했다. UI는 감지 대상과 현재 작업을 별도로 표시한다.

| 변경 | 동작 |
| --- | --- |
| 긴 분변 검출 | FOMO 후보를 LAB 연결 영역에 배정한다. 같은 영역은 하나로 묶고 잘린 방향으로 ROI를 늘린다. 화면 박스는 프레임 사이에서 스무딩한다. |
| 롤러 접근 | 320×240 영상의 기준선 높이와 각도를 설정한다. 분변 영역이 선에 닿으면 정지한다. 롤러 중앙에 들어온 상태가 연속으로 확인되면 UNO에 수거를 요청한다. |
| 설정 및 저장 | 웹의 설정 화면에서 높이와 각도를 보정한다. Windows 로컬 서버가 USB로 연결된 v4 보드에 설정을 저장한다. |
| 상태 UI | 감지 대상은 없음·분변·소변으로, UNO를 USB로 연결하면 현재 작업을 대기·이동·정렬·정지·수거 중·재확인으로 표시한다. 왼쪽 위에는 이동 방향을 표시한다. |

## UI 열기

ZIP을 풀고 `run_rollie_paw.py`가 있는 폴더에서 실행한다. Python 3.10 이상이 설치된 PC에서 패키지 설치 없이 실행할 수 있다.

```powershell
py .\run_rollie_paw.py
```

기본 브라우저가 자동으로 열린다. macOS/Linux에서는 `python3 run_rollie_paw.py`를 사용한다. 화면, 이미지, 설정 인터페이스는 인터넷 연결 없이 동작한다. 브라우저가 자동으로 열리지 않으면 터미널에 출력된 `127.0.0.1` 주소를 연다. 종료할 때는 터미널에서 `Ctrl+C`를 누른다.

**다른 상황 보기**에서 녹화 시나리오를 바꾼다. **설정**에서는 샘플 프레임의 롤러 기준선과 도달 판정이 높이·각도 변경에 따라 바뀐다. **Nicla에 저장**은 실제 v4 보드의 USB 드라이브에 설정을 기록한다. 자동 저장은 Windows에서 지원한다.

[AI 및 개발자용 인수인계](AI_HANDOFF.md)에 실행 경로, 데이터 흐름, 검증 명령을 정리했다.

실시간 USB 영상으로 보정할 때는 모터 전원을 끄고 [진단 뷰어](../../tools/v3_stool_diagnostics/README.md)를 연다. `C`로 높이를 잡고, `W` / `S`로 위아래, `J` / `L`로 각도를 조정한다. `[` / `]`로 정지 신호를 앞당길 수 있고, `P`로 실측한 값을 `roller_calibration.json`에 저장한다.

## 보드 설치

1. 기존 Nicla 드라이브를 백업한다.
2. [v4 보드 폴더](../../board_versions/v4)의 `.py` 파일, `labels.txt`, `.tflite`를 Nicla 드라이브 루트에 복사한다. 진단 창에서 저장한 `roller_calibration.json`을 복사하거나 웹의 **설정 → Nicla에 저장**을 사용한다.
3. USB 드라이브를 안전하게 추출하고 Nicla를 재시작한다. 보드는 켜질 때 보정값을 읽는다. 보정 파일이 없거나 잘못됐으면 정지 상태로 시작한다.

기존 UNO UART 규격을 사용한다. `0`은 정지, `5`는 수거 요청이다. 수거 시퀀스는 UNO가 실행한다. 웹 미리보기는 녹화 프레임이고, 별도의 [v3/v4 USB 모니터](../../sites/nicla-cleaner-landscape/README.md)에서 연결된 보드의 영상을 볼 수 있다.

## 휴대폰 앱 (선택)

v4 주행은 그대로 두고, 같은 보드에서 배변 기록 앱을 함께 쓸 수 있다.

1. 위 2번 파일에 더해 `app_http.py`, `app.html`을 복사한다.
2. `wifi_config_example.py`를 `wifi_config.py`로 복사해 `WIFI_MODE = "sta"`, 핫스팟 이름·비밀번호를 적는다. 휴대폰 핫스팟은 2.4 GHz로 켠다. 학교 Wi-Fi(WPA2-Enterprise)는 안 된다.
3. 보드를 켜면 Wi-Fi에 뒤에서 붙고, 시리얼에 `# app http ready: http://<IP>:8080/`이 나온다. 같은 핫스팟의 휴대폰으로 그 주소를 연다.

- 앱 처리는 매 프레임 UART 신호를 보낸 뒤에 돌고, UART에는 아무것도 쓰지 않는다. Wi-Fi가 없거나 앱 파일이 없으면 주행은 예전과 같다. 앱에서 오류가 나면 앱만 꺼진다.
- 앱 페이지를 처음 열 때(약 60 KB 전송) 그 프레임이 늦어지므로, 차량이 멈춰 있을 때 연다.
- 기록 확정 조건, 화면, 무료 Gemini 키 만드는 법은 [main의 docs/app.md](https://github.com/SuyongHuh1/nicla-tool/blob/main/docs/app.md)를 따른다.
- 보드에서 아직 실행해 보지 않았다. `tests/test_v4_app.py`가 PC에서 Wi-Fi 재연결, UART 출력 불변, v4 대상으로 상태 응답, 앱 오류 격리를 확인한다.


### 실시간 인식 화면 (Wi-Fi)

같은 Wi-Fi(핫스팟)에 붙은 휴대폰이나 노트북 브라우저에서 `http://<Nicla IP>:8080/view` 를 연다.

- 노란 박스: FOMO 모델 후보와 신뢰도(%) — 모델만 본 것
- 초록 박스: 색 확인과 5프레임 중 3프레임을 통과한 분변 — 차량이 실제로 따라가는 대상
- 위쪽 글자: 지금 UNO로 보내는 신호(STOP/LEFT/RIGHT/FORWARD/BACK/ARRIVED)와 fps

노란 박스만 뜨고 초록 박스가 안 뜨면 색 조건(진한 갈색)에서 떨어진 것이다. 박스가 아예 없으면 모델이 못 본 것이다.
영상은 그 프레임의 UART 신호를 보낸 뒤에 보낸다. 시청자는 한 명만 받고, 0.25초 안에 못 받는 시청자는 끊는다. 보는 동안 fps는 조금 떨어진다. 앱의 "기기" 탭 화면도 같은 영상을 쓴다.

## 이동 모듈 통합

[UNO 통합 스케치와 차량 팀 작업](../../vehicle/rollie_paw_uno/README.md)을 참고한다. UNO와 Nicla를 각각 USB에 연결하면 실시간 화면에서 감지 대상은 Nicla가 제공하고, 현재 작업은 UNO가 제공한다.

## 검증

[긴 분변 주행 비교](rollie-paw-long-stool-v3.jpg) · [중복 박스 비교](rollie-paw-long-stool-candidates.jpg) · [롤러 기준선 비교](rollie-paw-horizontal-roller-check.jpg)

긴 분변이 보이는 주행 구간(2715–2753번)에서 수정본은 39프레임 모두 박스 하나를 표시했다. 일부 프레임에서 분변 양 끝의 포함 범위가 개선됐다. 급격히 시점이 바뀌면 3/5 필터 때문에 박스가 잠깐 비는 구간이 있었다. 아래 샘플로 비교 사진을 다시 만들 수 있다.

```powershell
python -m pip install -r tools/v3_stool_diagnostics/requirements.txt
python tools/v3_stool_diagnostics/replay_regions.py docs/v4/validation/long-stool-drive.jsonl --frames 2715 2728 2738 2744 2755 2792 --roller-line-y 200 --sheet v4-comparison.jpg --out v4-replay.jsonl
```

PC 영상 재생, 보정 파일 저장·읽기, 주행 신호 시뮬레이션을 검증했다. 실차의 정지 거리와 수거 동작은 장착 후 검증한다. 소변은 UI와 검출 이벤트 표시를 지원한다. v4 보드 패키지는 분변 모델을 사용하므로 소변 실시간 판단에는 별도 모델과 실험이 필요하다.

## 기준 버전

- 보드 기준은 [팀 v3 스냅샷](https://github.com/SuyongHuh1/nicla-tool/tree/a0cc7f6f15121ebf0a90036aca6dc399e6eb1660/board_versions/v3)이다.
- UI 및 진단의 이전 버전은 [v3 라이브 대시보드](https://github.com/SuyongHuh1/nicla-tool/tree/21d29d53d4c20ebd63f9775db6157ffc53cd1556)다.
