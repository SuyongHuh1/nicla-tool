/*
 * 반려견 배설물 수거 로봇 - 차량(이동부) 아두이노
 *
 * Nicla Vision(nicla/stream_server.py)이 UART로 보내는 신호를 받아 움직인다.
 *   형식: ASCII 숫자 1개 + "\n", 115200bps, 100ms마다 반복 (바뀌면 즉시)
 *   0 정지   1 왼쪽   2 오른쪽   3 전진   4 후진
 *
 * 비전의 0은 "도착", "못 찾음", "놓침"을 모두 뜻한다. 여기서는
 * "접근하던 중 받은 0이 ARRIVE_CONFIRM_MS 이상 이어지면 도착"으로 보고 수거를 시작한다.
 * 비전은 방향을 반대로 바꿀 때도 잠깐(200~400ms) 0을 거치므로 짧은 0은 도착으로 보지 않는다.
 *
 *  IDLE ──(1~4 수신)──> APPROACH ──(0이 계속)──> 수거 시퀀스 ──> VERIFY
 *                                              (비전 무시)       ├─ 0만 옴   → 성공 → IDLE
 *                                                               └─ 1~4가 옴 → 재시도(APPROACH)
 *
 * 수거 중에는 배설물이 롤러에 끌려 올라가 화면에서 사라지는 게 정상이다.
 * 그래서 수거 시퀀스 동안은 비전 값을 무시하고, 끝난 뒤 다시 보이는지로 성공을 판정한다.
 */

// ================= 1. 비전 연결 =================
// UNO: Nicla TX → 아두이노 0번(RX), GND 공통. 아두이노 TX(1번)는 Nicla에 연결하지 말 것.
//      Nicla 핀은 3.3V라서 레벨 시프터 권장. 업로드할 때는 0번 선을 잠깐 뺄 것.
// Mega처럼 시리얼 포트가 여러 개인 보드는 Serial1로 바꾸면 USB(로그)와 분리된다.
#define VISION_PORT Serial
const long VISION_BAUD = 115200;   // stream_server.py의 VEHICLE_BAUD와 같게

// 1 = 시리얼 모니터 테스트: 마지막으로 입력한 숫자를 비전이 100ms마다 계속 보내는 것처럼 처리
#define SERIAL_TEST 0

// 0 = 롤러 수거 끄기. 신호대로 움직이기만 한다 (수동 주행·접근 테스트용)
#define PICKUP_ENABLED 1

enum : uint8_t { SIG_STOP = 0, SIG_LEFT = 1, SIG_RIGHT = 2, SIG_FORWARD = 3, SIG_BACK = 4 };
const char* const SIG_NAME[] = {"stop", "left", "right", "forward", "backward"};

// ================= 2. 핀 =================
const int ENA = 5, IN1 = 7, IN2 = 8, ENB = 6, IN3 = 9, IN4 = 10;
const int pins[] = {ENA, IN1, IN2, ENB, IN3, IN4};
const int ROLLER_PIN = 12;     // HIGH = 롤러 가동 (릴레이/MOSFET, 또는 롤러부 아두이노 입력핀으로)

// ================= 3. 튜닝값 =================
// 속도 (0~255). 너무 낮으면 바퀴가 안 돌 수 있음
const int FWD_SPEED  = 130;
const int BACK_SPEED = 110;
const int TURN_SPEED = 120;
const int PUSH_SPEED = 100;    // 수거하면서 밀고 들어가는 속도

// 회전은 "조금 돌고 → 멈춰서 보고"를 반복 (카메라 처리 지연 때문에 지나치게 도는 것 방지)
const unsigned long TURN_PULSE_MS  = 120;
const unsigned long TURN_SETTLE_MS = 150;

// 통신·도착 판정
const unsigned long COMM_TIMEOUT_MS   = 500;   // 이 시간 동안 아무것도 안 오면 정지
const unsigned long ARRIVE_CONFIRM_MS = 700;   // 접근 중 0이 이만큼 이어지면 도착
// ARRIVE_CONFIRM_MS는 COMM_TIMEOUT_MS보다 길어야 한다:
// 노트북 연결이 끊길 때 보드가 마지막으로 0을 한 번 보내는데, 그걸 도착으로 오해하지 않게.

// 수거 시퀀스 (이 구간에선 비전 무시)
const unsigned long ROLLER_SPINUP_MS = 300;    // 정지 후 롤러 먼저 가동
const unsigned long PUSH_MS          = 600;    // 롤러 돌리면서 천천히 전진 = 위치 오차 여유 (0이면 생략)
const unsigned long ROLLER_HOLD_MS   = 1500;   // 멈춘 채로 롤러 추가 회전
const unsigned long RETURN_EXTRA_MS  = 400;    // 밀고 들어간 것보다 이만큼 더 후진.
// 원래 자리로만 돌아오면 남은 배설물이 목표점에 그대로 있어서 비전이 0(도착)을 보내고,
// 그러면 성공으로 잘못 판정한다. 조금 더 물러나면 남은 게 있을 때 비전이 3(전진)을 보낸다.

// 수거 후 확인
const unsigned long VERIFY_WAIT_MS  = 500;     // 비전이 다시 잡을 때까지 대기
const unsigned long VERIFY_MS       = 1000;    // 이 시간 동안 1~4가 오는지 셈
const uint8_t       VERIFY_SEEN_MIN = 3;       // 1~4가 n번 이상 오면 '아직 남음'
const uint8_t       MAX_ATTEMPTS    = 3;       // 배설물 하나당 최대 수거 시도 횟수
const unsigned long GIVEUP_CLEAR_MS = 2000;    // 포기한 뒤 0이 이만큼 이어지면 다시 작동

const unsigned long TEST_REPEAT_MS = 100;      // SERIAL_TEST에서 입력값을 반복하는 주기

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
unsigned long zeroSince = 0;     // 0이 연속으로 오기 시작한 시각

bool turning = false;
unsigned long turnStart = 0;
uint8_t seenCount = 0, attempts = 0;
bool gaveUp = false;

// ================= 모터 / 롤러 =================
void drive(int L, int R) {   // -255~255, 음수 = 후진
  L = constrain(L, -255, 255);
  R = constrain(R, -255, 255);
  digitalWrite(IN1, L > 0); digitalWrite(IN2, L < 0); analogWrite(ENA, abs(L));
  digitalWrite(IN3, R > 0); digitalWrite(IN4, R < 0); analogWrite(ENB, abs(R));
}

void roller(bool on) {
  digitalWrite(ROLLER_PIN, on ? HIGH : LOW);
}

void startTurn(int L, int R) {
  drive(L, R);
  turning = true;
  turnStart = millis();
}

void setState(State s) {
  state = s;
  stateStart = millis();
  turning = false;
  seenCount = 0;
  Serial.print(F("[STATE] "));
  Serial.println(STATE_NAME[s]);
}

// ================= 비전 수신 =================
// '0'~'4'만 받는다. 줄바꿈·노이즈는 무시하고, 밀려 있으면 마지막 값만 쓴다.
bool readVision(uint8_t &out) {
  bool got = false;
  while (VISION_PORT.available()) {
    int c = VISION_PORT.read();
    if (c >= '0' && c <= '4') { out = (uint8_t)(c - '0'); got = true; }
  }
#if SERIAL_TEST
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
  for (int i = 0; i < 6; i++) pinMode(pins[i], OUTPUT);
  pinMode(ROLLER_PIN, OUTPUT);
  drive(0, 0);
  roller(false);

  Serial.begin(115200);              // 로그 (UNO에선 비전 수신과 같은 포트)
  VISION_PORT.begin(VISION_BAUD);
  Serial.println(F("vehicle ready"));
  zeroSince = millis();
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
      if (s == SIG_STOP) zeroSince = now;
    }
    sig = s;
    lastRxMs = now;
    if (state == ST_IDLE && sig != SIG_STOP && !gaveUp) { attempts = 0; setState(ST_APPROACH); }
    if (state == ST_APPROACH && sig != SIG_STOP && !turning) {   // 새 신호가 올 때만 움직임을 정한다
      switch (sig) {
        case SIG_LEFT:    startTurn(-TURN_SPEED,  TURN_SPEED); break;
        case SIG_RIGHT:   startTurn( TURN_SPEED, -TURN_SPEED); break;
        case SIG_FORWARD: drive( FWD_SPEED,  FWD_SPEED);       break;
        case SIG_BACK:    drive(-BACK_SPEED, -BACK_SPEED);     break;
      }
    }
    if (state == ST_VERIFY && now - stateStart >= VERIFY_WAIT_MS && sig != SIG_STOP) seenCount++;
  }
  bool commOk = (now - lastRxMs) < COMM_TIMEOUT_MS;

  switch (state) {

  // ---------- 대기 ----------
  case ST_IDLE:
    drive(0, 0);
    roller(false);
    if (gaveUp && commOk && sig == SIG_STOP && now - zeroSince >= GIVEUP_CLEAR_MS) {
      gaveUp = false;    // 포기 해제: 사람이 치웠거나 더 이상 안 보임
      Serial.println(F("포기 해제"));
    }
    break;

  // ---------- 접근 ----------
  case ST_APPROACH:
    if (!commOk) { Serial.println(F("! 통신 끊김 -> 정지")); setState(ST_IDLE); break; }

    if (sig == SIG_STOP) {                               // 0: 바로 멈추고, 계속되면 도착
      drive(0, 0);
      turning = false;
      if (now - zeroSince >= ARRIVE_CONFIRM_MS && now - stateStart >= ARRIVE_CONFIRM_MS) {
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

    if (turning) {                                       // 회전 펄스 진행 중
      unsigned long t = now - turnStart;
      if (t >= TURN_PULSE_MS + TURN_SETTLE_MS) turning = false;   // 끝 → 다음 신호로 판단
      else if (t >= TURN_PULSE_MS) drive(0, 0);                    // 멈춰서 화면 갱신 대기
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
      zeroSince = now;   // 지금부터 0이 GIVEUP_CLEAR_MS 이어져야 해제
      setState(ST_IDLE);
    }
    break;
  }
}
