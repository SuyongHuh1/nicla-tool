# Nicla Vision 소변 영역 라이브 검출

UNO와 Nicla Vision을 각각 같은 Windows PC의 USB 포트에 연결한다. UNO는 LED를
전환하고, Nicla Vision은 `OFF → ON` 두 장을 연속 촬영해 40×30 영역 마스크를 계산한다.
PC 화면은 왼쪽에 LED OFF, 오른쪽에 LED ON 영상과 초록색으로 표시한 마스크를 매번 갱신한다.
화면의 `OFF to ON`은 두 촬영 간격이고 `fps`는 초당 처리한 영상 쌍 수다.

## 처음 한 번 준비

1. [`codex/usb-led-triplet` 브랜치 ZIP](https://github.com/SuyongHuh1/nicla-tool/archive/refs/heads/codex/usb-led-triplet.zip)을 받아 압축을 푼다. Git을 쓰는 경우에는 아래 명령으로 같은 파일을 받을 수 있다.

   ```powershell
   git clone --depth 1 --branch codex/usb-led-triplet https://github.com/SuyongHuh1/nicla-tool.git
   ```

2. Arduino IDE에서 [`bench_led_usb.ino`](../vehicle/bench_led_usb/bench_led_usb.ino)를 열어 UNO에 업로드한다. 이전 OFF→ON→OFF 실험에서 이미 이 스케치를 올려 둔 UNO라면 다시 올릴 필요가 없다. LED는 기존 UNO 구동 회로에 연결하고, 제어 핀 번호를 확인한다. 업로드 전에 기존 UNO 스케치가 필요하면 원본을 보관한다.
3. OpenMV 펌웨어가 설치된 Nicla Vision과 UNO를 PC에 각각 연결한다. Arduino Serial Monitor, OpenMV IDE, 기존 영상 뷰어를 닫아 COM 포트를 비운다. PC가 USB로 두 보드를 동기화한다. Nicla용 런타임과 모델은 뷰어를 시작할 때 RAM에 올라간다.

## 실행

Python 3가 설치된 Windows에서 압축을 푼 폴더를 PowerShell로 열고 아래 명령으로 포트 목록을 확인한다. 첫 실행 때 뷰어의 Python 패키지를 설치한다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\run_wet_edge_windows.ps1 -ShowPorts
```

Python이 이미 설치돼 있지만 찾을 수 없다고 표시되면 `-Python 'C:\경로\python.exe'`를 덧붙인다.

`COM4`와 `COM5`, `7,8`을 실제 Nicla 포트, UNO 포트, UNO LED 제어 핀으로 바꿔 실행한다. 한 핀으로 두 LED를 같이 구동하면 핀 번호 하나를 넣는다. LOW에서 켜지는 회로에만 `-ActiveLow`를 추가한다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\run_wet_edge_windows.ps1 -NiclaPort COM4 -UnoPort COM5 -UnoLedPins '7,8'
```

`M`으로 마스크 표시를 토글하고 `Q` 또는 `Esc`로 끝낸다. GUI 없이 연결부터 검사하려면 끝에 `-Probe 10`을 붙인다. `-Settle`은 LED 전환 뒤 버리는 센서 프레임 수이며 기본값은 1이다. 카메라가 움직이면 두 장의 위치가 어긋날 수 있으므로 처음에는 카메라를 고정하고 젖은 바닥과 마른 바닥을 각각 같은 자세로 비교한다.

`Access is denied`가 나오면 해당 COM 포트를 사용하는 기존 뷰어나 시리얼 모니터를 닫고 다시 실행한다. 포트가 하나만 보이면 두 USB 케이블이 데이터 전송을 지원하는지, 그리고 두 장치가 각각 포트를 만드는지 먼저 확인한다.

## 차량과 함께 시험할 때

라이브 뷰어는 OFF·ON 촬영과 마스크 검출을 계속 반복한다. 차량 주행이나 정지는 뷰어가 제어하지 않는다. 주행 성능을 비교할 때는 정지 상태 결과를 기준으로 잡는다.

연속 주행으로 전환하기 전, 같은 젖은 바닥과 마른 바닥에서 정지·저속 주행 결과를 비교한다. `-Probe`와 화면의 `OFF to ON`으로 시간차를 측정하고, 두 이미지에서 같은 바닥 무늬가 얼마나 이동했는지와 마스크 오검출을 함께 본다. 320×240 영상의 8픽셀 이동은 40×30 모델 격자에서 한 칸에 해당하므로 이동량을 비교하는 기준으로 쓸 수 있다.

## 모델과 오프라인 결과

[`wet_edge_region_v1.json`](../models/wet_edge_region_v1.json)의 `pair` 계수를 Nicla에서 정수 연산으로 실행한다. ON은 촬영 때 사용한 **양쪽 LED를 동시에 켠 상태**다. 화면의 `scene score`는 참고용이며 후보의 유무는 마스크에서 계산한다.

한 배경에서 촬영한 홀드아웃 6묶음으로 확인했다. AI가 만든 마스크를 기준으로 젖은 바닥 4묶음의 평균 IoU는 **74.9%**, Dice는 **85.6%**였다. 마른 바닥 2묶음에서는 모두 오검출했다. 주행 중 정확도와 실제 두 보드를 연결한 상태의 처리 속도는 현장에서 따로 확인해야 한다.

원본 JPEG, AI 마스크와 기준 지표는 [재현 데이터](../datasets/urine_public/v1/README.md)에 있으며, `reproduce_wet_edge_windows.ps1`로 재학습·평가할 수 있다.
