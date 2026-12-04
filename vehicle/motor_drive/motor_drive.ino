/*
 * 반려견 배설물 수거 로봇 - 차량(이동부) 아두이노
 *
 * Nicla Vision(nicla/stream_server.py)이 UART로 보내는 신호를 받아 움직인다.
 *   형식: ASCII 숫자 1개 + "\n", 9600bps, 100ms마다 반복 (바뀌면 즉시)
 *   0 정지   1 왼쪽   2 오른쪽   3 전진   4 후진   5 도착
 *
 * 5(도착)는 비전이 고정한 대상이 목표점 허용 범위 안에 3프레임 연속 있을 때만 보낸다.
 * 수거는 5가 ARRIVE_CONFIRM_MS 이상 이어질 때만 시작한다.
 * 0은 "못 찾음·놓침·방향 전환 사이·수동 키 뗌"이므로 멈추기만 하고 도착으로 보지 않는다.
 *
 *  IDLE ──(1~5 수신)──> APPROACH ──(5가 계속)──> 수거 시퀀스 ──> VERIFY
 *                                              (비전 무시)       ├─ 0만 옴   → 성공 → IDLE
 *                                                               └─ 1~5가 옴 → 재시도(APPROACH)
 *
 * 수거 중에는 배설물이 롤러에 끌려 올라가 화면에서 사라지는 게 정상이다.
 * 그래서 수거 시퀀스 동안은 비전 값을 무시하고, 끝난 뒤 다시 보이는지로 성공을 판정한다.
 */

// ================= 1. 비전 연결 =================
// UNO: Nicla TX → 아두이노 A0(SoftwareSerial RX), GND 공통.
//      D2~D10, D12는 모터·롤러가 쓰므로 회로에서 비어 있는 A0을 쓴다.
//      0·1번(하드웨어 Serial)은 USB 로그·업로드 전용으로 비워 둔다 → 업로드할 때 선을 뺄 필요 없음.
//      A1은 SoftwareSerial의 TX로 잡히므로 다른 용도로 쓰지 말 것 (Nicla에 연결하지 않음).
//      Nicla 3.3V 출력은 UNO 입력 HIGH 기준(약 3.0V)을 넘어 보통 바로 읽힌다. 불안정하면 레벨 시프터.
// SoftwareSerial은 UNO에서 115200이 불안정해서 9600을 쓴다. 신호가 100ms에 2바이트라 충분하다.
// Mega처럼 하드웨어 시리얼이 여러 개인 보드는 USE_SOFT_SERIAL 0 + VISION_PORT Serial1.
#define USE_SOFT_SERIAL 1
const long VISION_BAUD = 9600;     // stream_server.py의 VEHICLE_BAUD와 같게
#if USE_SOFT_SERIAL
#include <SoftwareSerial.h>
const int VISION_RX_PIN = A0, VISION_TX_PIN = A1;
SoftwareSerial visionSerial(VISION_RX_PIN, VISION_TX_PIN);
#define VISION_PORT visionSerial
#else
#define VISION_PORT Serial1
#endif

// 1 = 시리얼 모니터 테스트: 비전 대신 USB 시리얼 모니터(115200)에 숫자를 입력한다.
//     마지막으로 입력한 숫자를 비전이 100ms마다 계속 보내는 것처럼 처리
#define SERIAL_TEST 0

// 0 = 롤러 수거 끄기. 신호대로 움직이기만 한다 (수동 주행·접근 테스트용)
#define PICKUP_ENABLED 1

enum : uint8_t { SIG_STOP = 0, SIG_LEFT = 1, SIG_RIGHT = 2, SIG_FORWARD = 3, SIG_BACK = 4, SIG_ARRIVED = 5 };
const char* const SIG_NAME[] = {"stop", "left", "right", "forward", "backward", "arrived"};

// ================= 2. 핀 (회로도 기준) =================
// 바퀴: TB6612FNG (A = 왼쪽, B = 오른쪽)
const int ENA = 5, IN1 = 7, IN2 = 8;    // PWMA, AIN1, AIN2
const int ENB = 6, IN3 = 9, IN4 = 10;   // PWMB, BIN1, BIN2
const int STBY_PIN = 12;                // TB6612 STBY: HIGH여야 바퀴가 돈다
const int pins[] = {ENA, IN1, IN2, ENB, IN3, IN4, STBY_PIN};

// 롤러: BLC-20R4 (Ext 모드) + PGM36
const int ROLLER_PWM   = 3;   // 속도. D3–GND 10kΩ 풀다운 → 리셋 중에도 0
const int ROLLER_DIR   = 4;   // J3 DIR
const int ROLLER_BRAKE = 2;   // J4 Brk
// 1N4148(띠가 아두이노 쪽)을 달면 아두이노는 선을 LOW로 당기기만 할 수 있다.
// 아래 값은 BLC-20R4 매뉴얼로 꼭 확인할 것 (롤러가 반대로 돌거나 안 돌면 여기만 바꾼다)
const int ROLLER_SPEED     = 180;    // 0~255
const int ROLLER_DIR_LEVEL = HIGH;   // 롤러가 반대로 돌면 LOW로
const int BRAKE_ON_LEVEL   = LOW;    // Brk를 GND로 당기면 브레이크라고 가정

// ================= 3. 튜닝값 =================
// 속도 (0~255). 너무 낮으면 바퀴가 안 돌 수 있음
const int FWD_SPEED  = 130;
const int BACK_SPEED = 110;
const int TURN_SPEED = 120;
const int PUSH_SPEED = 100;    // 수거하면서 밀고 들어가는 속도

// 회전·전진·후진 모두 "조금 움직이고 → 멈춰서 보고"를 반복한다.
// 비전은 화면을 보고 신호를 바꾸기까지 몇 프레임이 걸린다. 계속 달리면 그동안 목표점을 지나쳐
// 물체가 화면 밖으로 나가거나 놓친다 (폐루프 시뮬레이션: 5fps에서 10번 중 7번 엉뚱한 곳 도착).
const unsigned long TURN_PULSE_MS  = 120;
const unsigned long TURN_SETTLE_MS = 150;
const unsigned long MOVE_PULSE_MS  = 250;      // 전진·후진 펄스. 0이면 연속 주행 (예전 방식)
const unsigned long MOVE_SETTLE_MS = 150;

// 통신·도착 판정
const unsigned long COMM_TIMEOUT_MS   = 500;   // 이 시간 동안 아무것도 안 오면 정지
const unsigned long ARRIVE_CONFIRM_MS = 300;   // 5(도착)가 이만큼 이어지면 수거 시작

// 수거 시퀀스 (이 구간에선 비전 무시)
const unsigned long ROLLER_SPINUP_MS = 300;    // 정지 후 롤러 먼저 가동
const unsigned long PUSH_MS          = 600;    // 롤러 돌리면서 천천히 전진 = 위치 오차 여유 (0이면 생략)
const unsigned long ROLLER_HOLD_MS   = 1500;   // 멈춘 채로 롤러 추가 회전
const unsigned long RETURN_EXTRA_MS  = 400;    // 밀고 들어간 것보다 이만큼 더 후진.
// 원래 자리로만 돌아오면 남은 배설물이 목표점에 그대로 있어서 비전이 0(도착)을 보내고,
// 그러면 성공으로 잘못 판정한다. 조금 더 물러나면 남은 게 있을 때 비전이 3(전진)을 보낸다.

// 수거 후 확인
// 비전은 물체가 다시 보인 뒤 1~5를 보내기까지 최대 약 8프레임 걸린다
// (3/5 합의 3 + 대상 고정 3 + 신호 확정 2). 거기에 '남음' 판정용 신호 3번을 더 받아야 한다.
// 그래서 확인 시간은 비전의 가장 느린 FPS 기준으로 잡는다.
const unsigned long VISION_FRAME_MS = 200;     // 1000 / 비전 최저 FPS (5fps 기준). 실측 후 조정
const unsigned long VERIFY_WAIT_MS  = 500;     // 이 동안은 세지 않음 (후진 직후 흔들림)
const unsigned long VERIFY_MS       = 11 * VISION_FRAME_MS + 300;   // 5fps면 2.5초
const uint8_t       VERIFY_SEEN_MIN = 3;       // 1~5가 n번 이상 오면 '아직 남음'
const uint8_t       MAX_ATTEMPTS    = 3;       // 배설물 하나당 최대 수거 시도 횟수
const unsigned long GIVEUP_CLEAR_MS = 2000;    // 포기한 뒤 0이 이만큼 이어지면 다시 작동

const unsigned long TEST_REPEAT_MS = 100;      // SERIAL_TEST에서 입력값을 반복하는 주기
// 배선 확인용: 이 주기마다 "[LINK] 20회 수신, 마지막=stop"을 출력한다. 0이면 끔.
// 물체가 없으면 비전은 0만 보내고 [VISION] 로그는 바뀔 때만 찍히므로, 이게 없으면 선이 빠져도 모른다.
const unsigned long LINK_LOG_MS = 2000;

// ================= 상태 =================
enum State : uint8_t {
  ST_IDLE, ST_APPROACH,
  ST_PICK_SPINUP, ST_PICK_PUSH, ST_PICK_HOLD, ST_PICK_RETURN,
  ST_VERIFY
};
const char* const STATE_NAME[] = {
  "IDLE", "APPROACH",
  "PICK_SPINUP", "PICK_PUSH", "PICK_HOLD", "PICK_RETURN",
  "VERIFY"
};

State state = ST_IDLE;
unsigned long stateStart = 0;

uint8_t sig = SIG_STOP;          // 가장 최근 비전 신호
unsigned long lastRxMs = 0;      // 가장 최근 수신 시각
unsigned long sigSince = 0;      // 지금 신호가 연속으로 오기 시작한 시각

bool pulsing = false;            // 움직임 펄스 진행 중 (움직임 → 멈춤 → 다음 신호)
unsigned long pulseStart = 0, pulseOnMs = 0, pulseOffMs = 0;
uint8_t seenCount = 0, attempts = 0;
bool gaveUp = false;
int rxCount = 0;                 // LINK_LOG_MS 동안 받은 신호 수
unsigned long lastLinkLog = 0;

// ================= 모터 / 롤러 =================
void drive(int L, int R) {   // -255~255, 음수 = 후진
  L = constrain(L, -255, 255);
  R = constrain(R, -255, 255);
  digitalWrite(IN1, L > 0); digitalWrite(IN2, L < 0); analogWrite(ENA, abs(L));
  digitalWrite(IN3, R > 0); digitalWrite(IN4, R < 0); analogWrite(ENB, abs(R));
}

void roller(bool on) {
  if (on) {
    digitalWrite(ROLLER_DIR, ROLLER_DIR_LEVEL);
    digitalWrite(ROLLER_BRAKE, !BRAKE_ON_LEVEL);   // 브레이크 풀고
    analogWrite(ROLLER_PWM, ROLLER_SPEED);         // 속도 주기
  } else {
    analogWrite(ROLLER_PWM, 0);                    // 속도 0
    digitalWrite(ROLLER_BRAKE, BRAKE_ON_LEVEL);    // 브레이크
  }
}

void startPulse(int L, int R, unsigned long onMs, unsigned long offMs) {
  drive(L, R);
  pulsing = true;
  pulseStart = millis();
  pulseOnMs = onMs;
  pulseOffMs = offMs;
}

void startMove(int L, int R) {   // 전진·후진
  if (MOVE_PULSE_MS == 0) drive(L, R);   // 연속 주행: 다음 신호가 바뀔 때까지 계속
  else startPulse(L, R, MOVE_PULSE_MS, MOVE_SETTLE_MS);
}

void setState(State s) {
  state = s;
  stateStart = millis();
  pulsing = false;
  seenCount = 0;
  Serial.print(F("[STATE] "));
  Serial.println(STATE_NAME[s]);
}

// ================= 비전 수신 =================
// '0'~'5'만 받는다. 줄바꿈·노이즈는 무시하고, 밀려 있으면 마지막 값만 쓴다.
bool readVision(uint8_t &out) {
  bool got = false;
  while (VISION_PORT.available()) {
    int c = VISION_PORT.read();
    if (c >= '0' && c <= '5') { out = (uint8_t)(c - '0'); got = true; }
  }
#if SERIAL_TEST
  while (Serial.available()) {                 // 시리얼 모니터 입력
    int c = Serial.read();
    if (c >= '0' && c <= '5') { out = (uint8_t)(c - '0'); got = true; }
  }
  static uint8_t held = SIG_STOP;
  static unsigned long lastRepeat = 0;
  if (got) held = out;
  if (!got && millis() - lastRepeat < TEST_REPEAT_MS) return false;
  lastRepeat = millis();
  out = held;
  return true;
#else
  return got;
#endif
}

// ================= setup =================
void setup() {
  for (unsigned i = 0; i < sizeof(pins) / sizeof(pins[0]); i++) pinMode(pins[i], OUTPUT);
  pinMode(ROLLER_PWM, OUTPUT);
  pinMode(ROLLER_DIR, OUTPUT);
  pinMode(ROLLER_BRAKE, OUTPUT);
  drive(0, 0);
  roller(false);
  digitalWrite(STBY_PIN, HIGH);      // TB6612 깨우기 (LOW면 바퀴가 전혀 안 돈다)

  Serial.begin(115200);              // USB 로그 (비전 수신과 분리됨)
  VISION_PORT.begin(VISION_BAUD);
  Serial.println(F("vehicle ready"));
  sigSince = millis();
  setState(ST_IDLE);
}

// ================= loop =================
void loop() {
  unsigned long now = millis();

  // ---- 비전 신호 읽기 ----
  uint8_t s;
  if (readVision(s)) {
    if (s != sig) {
      Serial.print(F("[VISION] "));
      Serial.println(SIG_NAME[s]);
      sigSince = now;
    }
    sig = s;
    lastRxMs = now;
    rxCount++;
    // 5로도 시작: 물체가 처음부터 목표점에 있으면 1~4 없이 바로 5가 온다
    if (state == ST_IDLE && sig != SIG_STOP && !gaveUp) { attempts = 0; setState(ST_APPROACH); }
    if (state == ST_APPROACH && !pulsing) {   // 펄스가 끝난 뒤 받은 신호로 다음 움직임을 정한다
      switch (sig) {
        case SIG_LEFT:    startPulse(-TURN_SPEED,  TURN_SPEED, TURN_PULSE_MS, TURN_SETTLE_MS); break;
        case SIG_RIGHT:   startPulse( TURN_SPEED, -TURN_SPEED, TURN_PULSE_MS, TURN_SETTLE_MS); break;
        case SIG_FORWARD: startMove( FWD_SPEED,  FWD_SPEED);   break;
        case SIG_BACK:    startMove(-BACK_SPEED, -BACK_SPEED); break;
        default: break;                       // 0, 5는 아래 상태 처리에서 멈춘다
      }
    }
    if (state == ST_VERIFY && now - stateStart >= VERIFY_WAIT_MS && sig != SIG_STOP) seenCount++;
  }
  bool commOk = (now - lastRxMs) < COMM_TIMEOUT_MS;

  if (LINK_LOG_MS && now - lastLinkLog >= LINK_LOG_MS) {
    lastLinkLog = now;
    Serial.print(F("[LINK] "));
    if (rxCount > 0) {
      Serial.print(rxCount);
      Serial.print(F("회 수신, 마지막="));
      Serial.println(SIG_NAME[sig]);
    } else {
      Serial.println(F("신호 없음 - Nicla 전원·배선(PB9→A0, GND) 확인"));
    }
    rxCount = 0;
  }

  switch (state) {

  // ---------- 대기 ----------
  case ST_IDLE:
    drive(0, 0);
    roller(false);
    if (gaveUp && commOk && sig == SIG_STOP && now - sigSince >= GIVEUP_CLEAR_MS) {
      gaveUp = false;    // 포기 해제: 사람이 치웠거나 더 이상 안 보임
      Serial.println(F("포기 해제"));
    }
    break;

  // ---------- 접근 ----------
  case ST_APPROACH:
    if (!commOk) { Serial.println(F("! 통신 끊김 -> 정지")); setState(ST_IDLE); break; }

    if (sig == SIG_STOP || sig == SIG_ARRIVED) {         // 0·5: 바로 멈춤. 5가 계속되면 도착
      drive(0, 0);
      pulsing = false;
      if (sig == SIG_ARRIVED && now - sigSince >= ARRIVE_CONFIRM_MS) {
#if PICKUP_ENABLED
        attempts++;
        Serial.print(F(">> 도착, 수거 시도 "));
        Serial.println(attempts);
        setState(ST_PICK_SPINUP);
#else
        setState(ST_IDLE);
#endif
      }
      break;
    }

    if (pulsing) {                                       // 움직임 펄스 진행 중
      unsigned long t = now - pulseStart;
      if (t >= pulseOnMs + pulseOffMs) pulsing = false;   // 끝 → 다음 신호로 판단
      else if (t >= pulseOnMs) drive(0, 0);              // 멈춰서 화면 갱신 대기
    }
    break;

  // ---------- 수거 시퀀스: 여기서는 비전 값을 보지 않는다 (사라지는 게 정상) ----------
  case ST_PICK_SPINUP:                    // 정지 + 롤러 가동
    drive(0, 0);
    roller(true);
    if (now - stateStart >= ROLLER_SPINUP_MS) setState(ST_PICK_PUSH);
    break;

  case ST_PICK_PUSH:                      // 롤러 돌리면서 살짝 전진 → 위치 오차 여유
    drive(PUSH_SPEED, PUSH_SPEED);
    if (now - stateStart >= PUSH_MS) setState(ST_PICK_HOLD);
    break;

  case ST_PICK_HOLD:                      // 멈춘 채 롤러 계속 → 완전히 끌어올리기
    drive(0, 0);
    if (now - stateStart >= ROLLER_HOLD_MS) { roller(false); setState(ST_PICK_RETURN); }
    break;

  case ST_PICK_RETURN:                    // 밀고 들어간 것보다 조금 더 후진 → 남은 게 있으면 보이게
    drive(-PUSH_SPEED, -PUSH_SPEED);
    if (now - stateStart >= PUSH_MS + RETURN_EXTRA_MS) { drive(0, 0); setState(ST_VERIFY); }
    break;

  // ---------- 수거 확인 ----------
  case ST_VERIFY:
    drive(0, 0);
    if (now - stateStart < VERIFY_WAIT_MS + VERIFY_MS) break;

    if (!commOk) {
      Serial.println(F("! 통신 끊김 - 수거 확인 불가"));
      setState(ST_IDLE);
    } else if (seenCount < VERIFY_SEEN_MIN) {
      Serial.println(F(">> 수거 성공 (화면에서 사라짐 = 정상)"));
      setState(ST_IDLE);
    } else if (attempts < MAX_ATTEMPTS) {
      Serial.println(F(">> 아직 남아 있음 -> 재시도"));
      setState(ST_APPROACH);
    } else {
      Serial.println(F(">> 재시도 초과 -> 정지. 사람이 확인 필요"));
      gaveUp = true;
      sigSince = now;    // 지금부터 0이 GIVEUP_CLEAR_MS 이어져야 해제
      setState(ST_IDLE);
    }
    break;
  }
}
