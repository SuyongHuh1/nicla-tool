# 손으로 밀면서 LED 차분 비교하기

같은 UNO 스케치로 소변 영역을 연속 검출하려면 [OFF/ON 라이브 뷰어](wet_edge_nicla.md)를 사용한다.

Windows PC에 UNO와 Nicla Vision을 각각 USB로 연결한다. UNO는 기존 LED 회로를
제어하고, Nicla는 사진을 찍는다. UNO에서 상태 변경을 확인한 뒤 PC가 Nicla에
촬영을 요청한다. LED 전환 뒤 기본 한 프레임을 버리고 찍는다. 세 장을 모두
찍은 뒤 JPEG를 전송한다. 이 방식은 LED 상태와 촬영 요청의 순서를 보장하며,
센서 노출을 LED 신호에 직접 동기화하는 하드웨어 트리거와는 시간 정밀도가 다르다.

## 처음 한 번 준비

1. Arduino IDE에서 `vehicle/bench_led_usb/bench_led_usb.ino`를 열고 UNO에 업로드한다.
   업로드가 끝나면 Arduino 시리얼 모니터를 닫는다.
2. `nicla/usb_led_triplet.py`를 Nicla 드라이브의 루트에 복사한다. 보드에 `camlib.py`가
   없으면 `nicla/camlib.py`도 복사한다. 기존 `main.py`는 그대로 둔다. OpenMV IDE와
   기존 Nicla 뷰어를 닫아 COM 포트를 비운다.
3. 저장소 루트에서 아래 명령을 실행한다. 먼저 장치별 COM 번호를 확인하고,
   `--led-pin` 뒤에는 **이미 LED 회로에 연결된 UNO 제어 핀 번호**를 넣는다.

```powershell
python -m pip install -r laptop\requirements.txt
python -m serial.tools.list_ports -v
python laptop\usb_led_triplet.py --uno COM5 --nicla COM4 --led-pin 7 --scale 35
```

COM 번호와 `7`은 예시다. 좌우 LED를 UNO 핀 7번과 8번에서 각각 제어하는
회로라면 `--led-pin 7 8`로 지정한다. 두 LED가 동시에 켜지고 꺼진다. LOW일 때
켜지는 회로에만 `--active-low`를 추가한다. 보드나 포트가 헷갈리면 USB를 하나씩
연결하며 목록 변화를 보면 된다. Python은 기존 Nicla 뷰어가 실행되던 환경을 사용한다.

## 실험

- 먼저 카메라를 멈추고 `C`를 눌러 원본 세 장을 확인한다. 가운데 `ON`만 밝아져야 한다.
  화면에 전환 줄무늬가 보이거나 `OFF`에 LED 빛이 남으면 `--skip 2`로 다시 실행한다.
  시작 시 LED를 켠 채 노출·게인·화이트밸런스를 고정한다. 촬영 중에는 같은 조명 배치를 사용한다.
- 카메라와 LED의 상대 위치를 고정하고, 같은 바닥에서 거의 일정한 속도로 직진한다.
  `W`로 젖은 바닥, `D`로 마른 바닥, `C`로 조건 미지정 묶음을 찍는다.
  `R`은 라이브 화면으로 복귀하고 `Q`는 종료한다.
  혼자 밀면서 시험할 때는 `--delay 2`를 추가하면 키를 누르고 2초 뒤 세 장이 찍힌다.
- 결과 화면의 아래 왼쪽은 `ON − 직전 OFF`, 아래 가운데는 `ON − 앞뒤 OFF의 시간 가중 평균`이다.
  앞뒤 간격이 같으면 가중치가 반반이다. 색이 밝을수록 LED를 켰을 때의 밝기 증가가 크다.
  디스플레이의 두 차분은 같은 색 범위를 쓰며, `--scale`을 고정하면 여러 촬영도 같은 기준으로 비교할 수 있다.
- 젖은 위치가 계속 강조되고 마른 장판 무늬나 반사가 줄어드는지 두 결과를 비교한다.
  정지 상태에서도 젖은 영역이 흐리면 주행 성능을 평가하기 전에 LED 방향과 밝기부터 확인한다.

`captures/usb_led_triplet/<시간>/<번호>_<조건>/`에 원본 JPEG 3장, `comparison.png`,
부호를 보존한 `differences.npz`, `capture.json`이 저장된다. `capture_ms`는 보드에서
`snapshot()`이 반환된 시각의 상대값이다. 정확한 노출 시작 시각이나 센서 트리거 시각으로 해석하지 않는다.
이미 찍은 결과는 `python laptop\usb_led_triplet.py --replay <묶음 폴더>`로 다시 열 수 있다.
