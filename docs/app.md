# 배변 리포트 앱 (app.html + app_http.py)

휴대폰·노트북 브라우저에서 Nicla의 검출 수치와 사진을 받아 배변 기록과 건강 지표
(굳기 1~7, 색, 형태, 양, 이상 징후)를 남기는 앱이다. 사진은 선택적으로 LLM에 보내
지표를 자동으로 채운다.

```
Nicla Vision ──UART 0~5──> 차량 UNO          (기존)
     │
     └──Wi-Fi HTTP :8080──> app.html ──HTTPS──> LLM API (Gemini 무료 등급 등)
          /api/status  상태 JSON
          /api/snapshot.jpg  현재 화면
          /api/event.jpg     차량이 도착(신호 5)한 순간의 사진
          /api/events        도착 이벤트 목록 (최근 20개)
```

## 보드에 올리기

1. `nicla/app_http.py`, `nicla/app.html`을 보드 드라이브에 복사한다 (`stream_server.py`가 `main.py`인 곳).
2. `wifi_config.py`는 `WIFI_MODE = "sta"`로 휴대폰 핫스팟에 붙인다. AP 모드에서는 휴대폰에 인터넷이 없어 LLM 판정이 안 된다.
3. 시리얼 로그의 `# app http ready: http://<IP>:8080/` 주소를 휴대폰으로 연다. 보드에서 받은 페이지는 자동으로 연결된다.

`app_http.py`가 없으면 `stream_server.py`는 예전과 똑같이 동작한다.

## 동작과 한계

- `poll()`은 매 프레임 한 번 `poll(0)`만 한다. 요청이 있을 때만 응답하므로 그동안 제어 루프가 잠깐 멈춘다.
  `app.html`(약 60 KB)을 처음 받을 때가 가장 길다. 수거 중에는 페이지를 새로 열지 않는다.
- 소변(LED 차분) 필드는 `codex/usb-led-triplet` 브랜치의 파이프라인이 메인 루프에 합쳐지기 전까지 `null`이다.
- 굳기(`grade`)는 보드가 아직 만들지 않는다. 앱에서 직접 고르거나 LLM 판정으로 채운다.
- LLM 판정은 참고용이며 진단이 아니다. 키는 브라우저 localStorage에만 저장된다.
  Gemini 무료 등급은 요청 횟수 제한이 있고 입력이 Google 제품 개선에 쓰일 수 있다.
- 실제 보드·실제 LLM 키로는 아직 검증하지 않았다. `tests/test_app_http.py`는 CPython에서 스텁 카메라로 HTTP 경로만 확인한다.
