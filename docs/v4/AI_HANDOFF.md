# Rollie Paw v4 인수인계

## 시작

- GitHub 브랜치는 `codex/v4-rollie-paw`다. Windows는 ZIP을 푼 루트에서 `py .\run_rollie_paw.py`를 실행한다. macOS/Linux는 `python3 run_rollie_paw.py`를 사용한다.
- Python 3.10 이상이 필요하다. 미리보기는 표준 라이브러리만 사용한다. 런처가 비어 있는 로컬 포트를 골라 기본 브라우저를 열고, 접속 주소를 터미널에 출력한다.
- 실시간 진단과 녹화 재현의 Python 패키지는 `tools/v3_stool_diagnostics/requirements.txt`에 있다. 먼저 설치한 뒤에는 로컬 녹화 재현에 인터넷이 필요 없다.

## 주요 파일과 동작

| 파일 | 역할 |
| --- | --- |
| [run_rollie_paw.py](../../run_rollie_paw.py) | ZIP에서 바로 실행하는 진입점이다. |
| [iphone.html](../../sites/rollie-paw-v4/iphone.html) | 4:3 녹화 미리보기, 방향 표시, 감지 대상과 현재 작업, 롤러 보정 UI다. CSS, 이미지, 검출 예제 데이터는 모두 저장소에 있다. |
| [roller-preview-edges.js](../../sites/rollie-paw-v4/roller-preview-edges.js) | 녹화에서 추출한 대상의 열별 끝 좌표다. 브라우저가 높이와 각도가 바뀔 때 도달 여부를 다시 계산한다. |
| [calibration_server.py](../../tools/v3_stool_diagnostics/calibration_server.py) | 루프백에만 접속을 받는다. `GET /api/roller-calibration`은 연결과 파일 상태를 읽고, `POST`는 동일 출처 요청을 검증한 뒤 Windows USB 드라이브의 보정값을 갱신하고 다시 읽어 확인한다. |
| [viewer.py](../../tools/v3_stool_diagnostics/viewer.py) | Nicla USB 실시간 진단과 영상·JSONL 기록을 제공한다. `--attach --web-port 4173 --uno-port COM5`로 UNO 로그를 함께 연결한다. |
| [vehicle_status.py](../../tools/v3_stool_diagnostics/vehicle_status.py) | UNO USB 로그에서 현재 작업을 읽는다. 상태는 `/api/vehicle/state`에서 조회하고 영상은 `/api/v3/frame`으로 별도 조회한다. |
| [UNO 통합 스케치](../../vehicle/rollie_paw_uno/README.md) | 차량팀 적용 파일, 배선, 실시간 화면 실행 방법이 있다. |
| [board_versions/v4](../../board_versions/v4) | 배포용 보드 코드와 기존 분변 FOMO 모델이다. 부팅할 때 `roller_calibration.json`을 읽으며, 보정 파일이 없거나 잘못됐으면 정지 상태로 시작한다. |

## 재현 및 검증

- 브라우저에서 처음에 `없음 / 대기`가 표시되는지 확인한다. **다른 상황 보기**에서 이동·정렬·정지·수거 중·재확인을 확인한다. **설정**을 열었을 때 롤러 선이 표시되고 높이·각도에 따라 판정이 바뀐다.
- 아래 명령은 USB 저장 API 테스트와 롤러 검출 테스트를 실행한다. HTTP 테스트는 임시 폴더를 사용한다.

```text
python -m pip install pytest -r tools/v3_stool_diagnostics/requirements.txt
python -m pytest -q tests/test_nicla_calibration_server.py tests/test_v3_stool_regions.py tests/test_vehicle_status.py
```

- [v4 안내](README.md#검증)의 재생 명령은 `docs/v4/validation/`에 포함된 JPEG ZIP과 JSONL로 PC 비교 결과를 만든다. 긴 분변 주행 구간 2715–2753에서 39프레임에 박스 하나씩 유지됐다.
- 실제 롤러 선과 정지 거리는 차량 장착 후 확인한다. UI의 소변 화면은 예시이며, v4 보드의 FOMO 모델은 분변용이다. 설치와 USB 저장 절차는 [v4 안내](README.md#보드-설치)에 있다.
