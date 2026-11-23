# 캘리브레이션 + 백색 LED 액체 촬영 (USB / OpenMV IDE)

오늘 목표: 바닥 좌표 보정과 LED 켬/끔에서 액체가 보이는지 확인.
소변과 물을 구분하는 모델, 차량 주행, RGB 분석은 포함하지 않는다.
PC에서 문법·파일 연결을 확인했으며 실제 보드 동작은 현장에서 확인해야 한다.

## 준비

- Nicla Vision에 OpenMV 펌웨어와 OpenMV IDE 사용. Arduino IDE용 스케치가 아니다.
- 외부 백색 LED + 전류 제한 저항 + 3.3V 제어 신호에 적합한 드라이버/MOSFET.
  D0는 드라이버의 제어 입력에 연결하고 GND를 공통으로 연결한다.
  LED 전원을 D0에서 직접 공급하지 않는다. RGB 모듈이면 실제 배선에 맞춰
  한 채널만 사용한다. 내장 상태 LED는 바닥 조명 대체품이 아니다.
- 저장소의 nicla/camlib.py, nicla/led_check.py, nicla/experiment_capture.py를
  보드 드라이브에 복사한다. 기존 main.py는 덮어쓰지 않는다.
- 이 문서의 보드 스크립트는 OpenMV IDE에서 열고 실행 버튼으로 실행한다.
  PC Python으로 실행하지 않는다. 다른 USB 뷰어는 종료한다.
- PC 분석 준비: 저장소 루트에서 python -m pip install -r laptop/requirements.txt

## 1. LED만 확인

OpenMV IDE에서 led_check.py를 열고 실행한다.
기본 D0, active-high이며 1초 켬/1초 끔을 10회 반복한 뒤 꺼진다.
LED_PIN, ACTIVE_HIGH는 실제 회로에 맞춘다. 로그뿐 아니라 LED가 실제로
켜지고 바닥을 비추는지 확인한다.

## 2. 캘리브레이션 촬영

results/calib/chessboard_9x7_20mm.pdf를 실제 크기 100%로 출력한다.
50mm 막대를 자로 확인한다. 카메라를 실제 높이/각도로 고정하고
격자 전체(9x7칸, 내부 교차점 8x6)가 보이도록 바닥에 평평하게 놓는다.
안 보이면 카메라 장착을 임의로 바꾸기보다 더 작은 칸의 보드를 생성한다.
예: python laptop/calibrate.py board --square-mm 10
분석할 때도 동일한 --square-mm 10을 지정해야 한다.

experiment_capture.py 상단:
- MODE = "calibration"
- LABEL = "floor"
- 실제 CAMERA_HEIGHT_MM, CAMERA_TILT_DEG, FLOOR_ID 기록

실행 후 10초 동안 IDE 영상으로 위치를 확인한다. 이후 LED를 끄고
floor.jpg와 session.json을 새 폴더에 저장한다. 격자판이 로봇/롤러에서
떨어진 거리와 방향도 별도로 기록한다. 좌표 원점은 격자 기준이며
로봇/롤러 기준 좌표 변환은 아직 구현되지 않았다.

## 3. 액체 사진 쌍 촬영

종이를 치우고 실제 바닥재 위에서 촬영한다. 카메라 장착은 유지한다.
experiment_capture.py 상단:
- MODE = "wet"
- LABEL = "water_room_on" (조건마다 변경)
- LED_PIN / ACTIVE_HIGH는 LED 확인 단계와 동일

LED를 켠 상태로 카메라가 자동 조정된 뒤 노출/게인/화이트밸런스를 잠근다.
10초 미리보기 후 LED 켬/끔을 번갈아 촬영하고 각 전환 뒤 2프레임을 버린다.
기본 5쌍이며 JPEG 원본과 촬영 설정을 함께 보드에 저장한다.
새 폴더를 만들므로 이전 사진을 덮어쓰지 않는다. 촬영 완료/예외 시 LED를 끈다.
미리보기에서 흰색으로 포화되거나 너무 어두우면 조명 위치/밝기를 바꾸고 재실행한다.
잠금 오류가 발생하면 사진을 찍지 않고 오류를 출력한다.
카메라·조명·액체는 촬영 동안 정지시킨다.

최소 조건:
- water_room_on: 물 + 실내등 켬
- water_room_off: 물 + 실내등 끔
- tea_room_on: 보리차 (선택; 실제 소변 검증을 대신하지 않음)
- dry_pet 또는 dry_metal: 마른 반사체, 물 없이
- dry_floor: 빈 바닥

각 조건은 별도 실행. 먼저 한 쌍의 on/off가 제대로 구분되는지 확인한다.
PAIR_COUNT는 늘릴 수 있지만 보드 저장 공간을 확인한다.
이 스크립트의 정상 종료/중단 처리와 별개로 보드 리셋 시에는 드라이버의
하드웨어 풀다운 등으로 기본 꺼짐 상태가 유지되어야 한다.

## 4. PC로 복사하고 분석

촬영 완료 후 IDE 실행을 멈추고 보드의 experiment_captures 안의 세션 폴더를
PC 저장소의 captures 아래로 복사한다. USB 드라이브가 보이지 않으면 IDE의
파일 전송 기능으로 내려받는다. 촬영 도중 보드 파일을 PC에서 수정하지 않는다.

예시 (실제로 생성된 폴더명으로 교체):
~~~powershell
python laptop/run_experiment.py calibration captures/calibration_floor_0001
python laptop/run_experiment.py wet captures/wet_water_room_on_0001
python laptop/run_experiment.py wet captures/wet_water_room_on_0001 --pair 2
~~~

액체 분석창에서는 왼쪽 원본의 액체 영역 드래그 → Enter,
주변 마른 바닥 드래그 → Enter. 마른 PET/금속 실험에서는 첫 영역에
반사체를 선택한다. dry_floor는 두 마른 영역을 비교하는 참고 조건이다.
각 쌍을 별도로 분석하며 5쌍 통합 정확도를 자동 산출하지 않는다.

캘리브레이션 결과: results/calib/<세션명>/의 JSON과 확인 PNG.
액체 결과: results/wet/<세션명>_pair_NNN.json, PNG, summary.md.

## 해석

- fit_rms_mm은 보정에 쓴 격자점의 잔차이며 독립적인 거리 정확도가 아니다.
- diff d' >= 3은 이 프로젝트의 초기 가시성 기준이다.
- VISIBLE은 다른 색/밝기 단서가 좋아도 나오므로 diff 열을 따로 본다.
- coverage는 선택한 사각 ROI의 반응 비율이다. 액체의 실제 마스크 면적이나
  최종 청소 bbox 포함률과 다르다.
- 마른 반사체도 강하게 반응하면 액체 판별에 부족하다.
- 이 스크립트는 RGB, 물/소변 구별, 실시간 자율 검출을 구현하지 않는다.
