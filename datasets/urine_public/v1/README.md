# 소변 영역 검출 재현 데이터 v1

2026년 12월 5일 Nicla Vision으로 촬영한 완성 묶음 29개의 원본 JPEG와 당시 저장한
AI 영역 마스크다. 이미지는 320×240이다. 각 묶음에는 `OFF`와 `ON`이 한 장씩 있으며,
이때 ON은 좌우 LED를 **둘 다** 켠 조건이다. 이 릴리스는 Nicla 영역 모델의 OFF/ON
실험에 사용한 데이터로 구성했다.

| 파일 | 내용 |
| --- | --- |
| `images/` | 원본 58장 (OFF 29장, ON 29장) |
| `ai_masks/` | OFF 영상 기준 영역 초안 29장 (PNG, 0은 배경, 255는 영역) |
| `manifest.jsonl` | 묶음 ID, 촬영 그룹 ID, 조건, OFF·ON·마스크 파일 경로 및 경계 사용 여부 |
| `reference_metrics.json` | 시드, 학습·평가 묶음 ID, 기준 지표 및 샘플별 결과 |
| `checksums.sha256` | 입력 파일 SHA-256 검증 목록 |

`c001`과 `c002`는 젖은 장면 25묶음이고 `c003`은 마른 바닥 4묶음이다. 바닥은
`bg001` 한 종류였다. AI 초안은 OFF 이미지의 LAB 색 대비를 바탕으로 만들었고,
사람이 픽셀 단위로 검수하기 전의 라벨이다. 젖은 장면 중 경계가 보인 8묶음만
영역 정답으로 사용한다. 마른 장면의 마스크는 모두 비어 있다. 메타데이터의
`puddle_id`는 촬영 그룹을 구분하며, 각 그룹이 별도의 물리적 웅덩이인지는 확인되지 않았다.

## 학습과 평가 재현

GitHub에서 브랜치 ZIP을 받아 압축을 풀고, 저장소 루트의 PowerShell에서 다음을 실행한다.
Windows용 Python 3.12와 첫 패키지 설치 때 사용할 인터넷 연결이 필요하다. 카메라와 UNO는
오프라인 학습·평가에 필요하지 않다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\reproduce_wet_edge_windows.ps1
```

Python 런처가 없는 경우 위 명령에 `-Python 'C:\경로\python.exe'`를 덧붙인다.
목적지를 고르려면 `-Output 'C:\경로\새_결과_폴더'`를 사용한다.

macOS 또는 Linux에서는 Python 3.12 가상환경을 활성화한 뒤 아래 명령을 실행한다.

```bash
python -m pip install -r laptop/requirements-wet-edge.txt
python laptop/reproduce_wet_edge.py --output training_runs/wet_edge_v1
```

재현 코드는 체크섬을 확인하고, 시드 42로 23개 학습·6개 홀드아웃 묶음을 기존 분할과
같게 구성한다. 같은 설정으로 한 장 입력(OFF 또는 ON)과 두 장 입력(OFF+ON)을 각각
학습한다. 두 모델 모두 Nicla와 같은 40×30 정수 추론 코드를 써서 평가한다. 결과는
`training_runs/wet_edge_v1_*` 아래에 모델 JSON, 지표 JSON, 예측 마스크와 비교 이미지로
저장된다. 배포 모델 계수와 기준 평가 수치의 일치 여부도 출력한다.

홀드아웃에서 OFF+ON은 젖은 4묶음의 AI 초안 대비 평균 IoU **74.9%**, Dice **85.6%**였고,
마른 바닥 2묶음 모두에서 마스크가 나왔다. 이 점수는 해당 촬영 조건의 AI 초안에 대한
영역 일치도다. 실기기 라이브 실행은 [UNO·Nicla 연결 안내](../../../docs/wet_edge_nicla.md)를 참고한다.
