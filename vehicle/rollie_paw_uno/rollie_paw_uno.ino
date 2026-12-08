/*
 * Rollie Paw v4 - 이동부 통합안
 *
 *  IDLE ──(배설물 보임)──> APPROACH ──(Okay 연속 확인)──> 수거 시퀀스 ──> VERIFY
 *                            │                          (비전 무시)        ├─ 안 보임  → 성공 → IDLE
 *                            └─(정지 명령)─> 정지 대기                     └─ 아직 보임 → 재시도(APPROACH)
 *
 *  수거 중에는 배설물이 끌려 올라가면서 화면에서 사라지는 게 정상이다.
 *  그래서 수거 시퀀스 동안은 비전 값을 무시하고, 끝난 뒤에 "안 보이면 성공"으로 판정한다.
 *
 *  [우리 시스템 적용판 - 이동부 전용]
 *   - 이동부 : L293D, TT 모터 좌2/우2
 *   - 롤러부 : 이 보드에서 제어하지 않음 (수거 시퀀스는 바퀴 동작만 수행)
 *   - 비전부 : Nicla Vision edge_main.py
 *              UART4 TX = PB9(헤더의 'SDA' 표기 핀) -> 우노 A0, GND 공통, 9600bps
 *              "<숫자>\n" 형식. 값이 바뀌면 즉시, 아니면 100ms마다 재전송
 *              0 stop(안 보임) 1 left 2 right 3 forward 4 backward 5 arrived
 *   [변경] 표시가 원본 대비 바뀐 곳
 */
#include <Wire.h>
#include <SoftwareSerial.h>

// ================= 1. 통신 방식 =================
//  1 : I2C 마스터   - 이 보드가 Nicla(슬레이브)에 1바이트 요청  (보내준 예제 구조)
//  2 : I2C 슬레이브 - Nicla가 이 보드에 1바이트 씀
//  3 : 시리얼 테스트 - 시리얼 모니터(115200)에 0~5 입력. 비전부 없이 모터부만 테스트
//  4 : [변경] UART 단방향 - Nicla TX -> 우노 A0 (SoftwareSerial 9600). 선 2개(TX, GND)
//
//  ※ Nicla Vision은 3.3V 보드. 우노 I2C(모드 1,2)는 내부 풀업으로 SDA/SCL을 5V로 끌어올리므로
//    I2C로 쓸 땐 양방향 레벨 컨버터(BSS138 모듈 등)를 A4/A5와 Nicla 사이에 넣을 것.
//    모드 4는 Nicla가 보내기만 하고 우노는 받기만 해서 Nicla 쪽에 5V가 들어갈 일이 없음(추가 부품 X).
#define COMM_MODE 4           // [변경] Nicla UART. 모터만 시험할 땐 3
const uint8_t I2C_ADDR = 8;    // 모드1: 비전부 주소 / 모드2: 이 보드 주소
const int VISION_RX = A0;      // [변경] 모드4: Nicla TX 연결
const int VISION_TX_UNUSED = A1;   //        SoftwareSerial이 요구하는 TX 핀 (배선하지 않음)
const long VISION_BAUD = 9600;

// ================= 2. 명령 번호 (비전부와 반드시 같게) =================
enum : uint8_t {
  CMD_NONE     = 0,  // Nicla가 바퀴 정지를 요청함
  CMD_LEFT     = 1,  // 롤러 중심보다 왼쪽
  CMD_RIGHT    = 2,  // 롤러 중심보다 오른쪽
  CMD_STRAIGHT = 3,  // 정면, 아직 멂
  CMD_BACK     = 4,  // 너무 가까움 / 지나침
  CMD_OKAY     = 5   // 롤러 중앙 정렬 완료
};
// Nicla approach_control 번호와 1:1 일치 (0 stop=NONE ... 5 arrived=OKAY). '\n'은 parseCmd에서 무시됨
const char* const CMD_NAME[] = {"NONE", "LEFT", "RIGHT", "STRAIGHT", "BACK", "OKAY"};

// ================= 3. 핀 (L293D) =================
// 왼쪽 TT 2개 : EN1,2(1번 핀)=D5, IN1(2번)=D7, IN2(7번)=D8, 출력 3/6번
// 오른쪽 TT 2개: EN3,4(9번 핀)=D6, IN3(10번)=D9, IN4(15번)=D10, 출력 11/14번
// Vs(8번)=XL4015 7.5V, Vss(16번)=아두이노 5V, 4/5/12/13번=GND
const int ENA = 5, IN1 = 7, IN2 = 8, ENB = 6, IN3 = 9, IN4 = 10;
const int pins[] = {ENA, IN1, IN2, ENB, IN3, IN4};
// [변경] 원본의 ROLLER_PIN(D12) 삭제 - 롤러부는 이 보드에서 제어하지 않음
// I2C는 UNO 기준 A4(SDA), A5(SCL). 모든 보드 GND는 반드시 공통으로.

// 바퀴 방향이 반대로 돌면 -1  [변경]
const int LEFT_SIGN = 1;
const int RIGHT_SIGN = 1;

// ================= 4. 튜닝값 =================
// 속도 (0~255). 너무 낮으면 바퀴가 안 돌 수 있음
// [변경] L293D는 칩에서 1.5~2V를 잃어서 원래 값(100~130)으로는 모터가 '삐-' 소리만 내고 못 돎
const int FWD_SPEED  = 200;
const int BACK_SPEED = 190;
const int TURN_SPEED = 220;    // 4륜 제자리 회전은 힘이 가장 많이 듦
const int PUSH_SPEED = 180;    // 수거하면서 밀고 들어가는 속도
// [변경] 출발할 때 잠깐 최대 출력으로 정지 마찰을 끊고 목표 속도로 내림
const int KICK_PWM = 255;
const unsigned long KICK_MS = 40;

// 회전은 "조금 돌고 → 멈춰서 보고"를 반복 (카메라 처리 지연 때문에 지나치게 도는 것 방지)
const unsigned long TURN_PULSE_MS  = 120;
// [변경] 150 -> 450: Nicla는 약 8fps + 5프레임 중 3프레임 합의라 회전 결과가 신호에 반영되기까지
//        0.4초 안팎 걸림. 너무 짧으면 지난 LEFT/RIGHT를 보고 계속 돌아 지나침
const unsigned long TURN_SETTLE_MS = 450;

// 판정 여유 (캘리브레이션 오차 대비)
const uint8_t       OK_CONFIRM      = 3;     // Okay가 연속 n번 와야 수거 시작
const unsigned long LOST_GRACE_MS   = 600;   // [변경] 400 -> 600 (합의 필터 지연 반영)   // 이 시간 동안 계속 안 보여야 '놓침' (한두 프레임 깜빡임 무시)
const unsigned long COMM_TIMEOUT_MS = 500;   // 통신이 이 시간 이상 끊기면 정지 (Nicla 재전송 100ms의 5배)

// 수거 시퀀스 (이 구간에선 비전 무시)
const unsigned long ROLLER_SPINUP_MS = 300;   // 정지 후 롤러 먼저 가동
const unsigned long PUSH_MS          = 600;   // 롤러 돌리면서 천천히 전진 = 위치 오차 여유 (0이면 생략)
const unsigned long ROLLER_HOLD_MS   = 1500;  // 멈춘 채로 롤러 추가 회전

// 수거 후 확인
const unsigned long VERIFY_WAIT_MS  = 800;    // [변경] 500 -> 800: 정지 후 합의 필터가 새 화면으로 채워질 시간
const unsigned long VERIFY_MS       = 1000;   // [변경] 700 -> 1000: 100ms 재전송 기준 약 10회 수신 중 3회 이상이면 '남음'
const uint8_t       VERIFY_SEEN_MIN = 3;      // n번 이상 보이면 '아직 남음'
const uint8_t       MAX_ATTEMPTS    = 3;      // 배설물 하나당 최대 수거 시도 횟수
const unsigned long GIVEUP_CLEAR_MS = 2000;   // 포기한 뒤 이 시간 동안 안 보이면(사람이 치움) 다시 작동

const unsigned long POLL_MS = 50;             // 비전 읽기 주기 (모드 1, 3)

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

uint8_t cmd = CMD_NONE;           // 가장 최근 비전 명령
unsigned long lastRxMs = 0;       // 가장 최근 수신 시각
unsigned long lastSeenMs = 0;     // 마지막 이동 또는 수거 요청 시각

bool turning = false;
unsigned long turnStart = 0;
uint8_t okCount = 0, seenCount = 0, attempts = 0;
bool gaveUp = false;
int requestedLeft = 0, requestedRight = 0;
bool kickingLeft = false, kickingRight = false;
unsigned long kickLeftSince = 0, kickRightSince = 0;

// ================= 모터 / 롤러 =================
void driveRaw(int L, int R) {
  digitalWrite(IN1, L > 0); digitalWrite(IN2, L < 0); analogWrite(ENA, abs(L));
  digitalWrite(IN3, R > 0); digitalWrite(IN4, R < 0); analogWrite(ENB, abs(R));
}

int sgn(int v) { return (v > 0) - (v < 0); }

void drive(int L, int R) {   // -255~255, 음수 = 후진
  L = constrain(L * LEFT_SIGN, -255, 255);
  R = constrain(R * RIGHT_SIGN, -255, 255);
  const unsigned long now = millis();
  if (!L) kickingLeft = false;
  else if (sgn(L) != sgn(requestedLeft)) { kickingLeft = true; kickLeftSince = now; }
  if (!R) kickingRight = false;
  else if (sgn(R) != sgn(requestedRight)) { kickingRight = true; kickRightSince = now; }
  requestedLeft = L;
  requestedRight = R;
}

void applyDrive(unsigned long now) {
  if (kickingLeft && now - kickLeftSince >= KICK_MS) kickingLeft = false;
  if (kickingRight && now - kickRightSince >= KICK_MS) kickingRight = false;
  driveRaw(kickingLeft ? sgn(requestedLeft) * KICK_PWM : requestedLeft,
           kickingRight ? sgn(requestedRight) * KICK_PWM : requestedRight);
}

// [변경] 롤러부 제어 없음. 수거 시퀀스 흐름을 유지하려고 빈 함수로 남김
void roller(bool on) { (void)on; }

void startTurn(int L, int R) {
  drive(L, R);
  turning = true;
  turnStart = millis();
}

void setState(State s) {
  state = s;
  stateStart = millis();
  turning = false;
  okCount = 0;
  seenCount = 0;
  Serial.print(F("[STATE] "));
  Serial.println(STATE_NAME[s]);
}

enum DashboardTask : uint8_t { TASK_IDLE, TASK_MOVE, TASK_ALIGN, TASK_STOP, TASK_COLLECT, TASK_VERIFY };
const char* const TASK_NAME[] = {"IDLE", "MOVE", "ALIGN", "STOP", "COLLECT", "VERIFY"};

void publishTask(unsigned long now) {
  static uint8_t previous = 255;
  static unsigned long last = 0;
  DashboardTask task;
  switch (state) {
    case ST_IDLE: task = gaveUp ? TASK_STOP : TASK_IDLE; break;
    case ST_APPROACH:
      if (!requestedLeft && !requestedRight) task = TASK_STOP;
      else task = sgn(requestedLeft) != sgn(requestedRight) ? TASK_ALIGN : TASK_MOVE;
      break;
    case ST_VERIFY: task = TASK_VERIFY; break;
    default: task = TASK_COLLECT; break;
  }
  if ((task != previous || now - last >= 250) && Serial.availableForWrite() >= 20) {
    Serial.print(F("[TASK] "));
    Serial.println(TASK_NAME[task]);
    previous = task;
    last = now;
  }
}

// ================= 비전 통신 =================
// 0~5 숫자로 와도, '0'~'5' 문자로 와도 받아준다. 그 외(노이즈, 줄바꿈)는 무시
bool parseCmd(int raw, uint8_t &out) {
  if (raw >= '0' && raw <= '5') raw -= '0';
  if (raw < CMD_NONE || raw > CMD_OKAY) return false;
  out = (uint8_t)raw;
  return true;
}

#if COMM_MODE == 1
// 이 보드가 비전부에 1바이트 요청
bool readVision(uint8_t &out) {
  static unsigned long lastPoll = 0;
  if (millis() - lastPoll < POLL_MS) return false;
  lastPoll = millis();
  if (Wire.requestFrom(I2C_ADDR, (uint8_t)1) != 1) return false;   // 응답 없음
  return parseCmd(Wire.read(), out);
}

#elif COMM_MODE == 2
// 비전부가 이 보드에 써 준 마지막 바이트
volatile uint8_t rxRaw = 0;
volatile bool rxFlag = false;
void onReceiveEvent(int n) {
  while (Wire.available()) { rxRaw = Wire.read(); rxFlag = true; }
}
bool readVision(uint8_t &out) {
  noInterrupts();
  bool f = rxFlag; uint8_t v = rxRaw; rxFlag = false;
  interrupts();
  return f && parseCmd(v, out);
}

#elif COMM_MODE == 4
// [변경] Nicla가 UART로 보낸 바이트 중 마지막 유효값 (Nicla는 주기적으로 계속 보내야 함)
SoftwareSerial vision(VISION_RX, VISION_TX_UNUSED);
bool readVision(uint8_t &out) {
  bool got = false;
  while (vision.available()) {
    uint8_t v;
    if (parseCmd(vision.read(), v)) { out = v; got = true; }
  }
  return got;
}

#elif COMM_MODE == 3
// 시리얼 모니터에 입력한 마지막 숫자를 비전이 계속 보내는 것처럼 흉내
bool readVision(uint8_t &out) {
  static uint8_t held = CMD_NONE;
  static unsigned long lastPoll = 0;
  while (Serial.available()) {
    uint8_t v;
    if (parseCmd(Serial.read(), v)) held = v;
  }
  if (millis() - lastPoll < POLL_MS) return false;
  lastPoll = millis();
  out = held;
  return true;
}
#endif

// ================= setup =================
void setup() {
  for (int i = 0; i < 6; i++) pinMode(pins[i], OUTPUT);
  drive(0, 0);
  applyDrive(millis());

  Serial.begin(115200);
#if COMM_MODE == 1
  Wire.begin();
#if defined(WIRE_HAS_TIMEOUT)
  Wire.setWireTimeout(3000, true);   // 모터 노이즈로 I2C가 걸려도 프로그램이 멈추지 않게
#endif
#elif COMM_MODE == 2
  Wire.begin(I2C_ADDR);
  Wire.onReceive(onReceiveEvent);
#elif COMM_MODE == 4
  vision.begin(VISION_BAUD);
#endif
  Serial.println(F("motor ready"));
  setState(ST_IDLE);
  publishTask(millis());
}

// ================= loop =================
void loop() {
  unsigned long now = millis();

  // ---- 비전 값 읽기 ----
  uint8_t c;
  bool fresh = readVision(c);
  if (fresh) {
    // Apply the approach stop before writing to the USB log.
    if (state == ST_APPROACH && (c == CMD_NONE || c == CMD_OKAY)) {
      turning = false;
      drive(0, 0);
      applyDrive(now);
    }
    if (c != cmd) { Serial.print(F("[VISION] ")); Serial.println(CMD_NAME[c]); }
    cmd = c;
    lastRxMs = now;
    if (c != CMD_NONE) lastSeenMs = now;
  }
  bool commOk = (now - lastRxMs) < COMM_TIMEOUT_MS;
  bool seen = (cmd != CMD_NONE);
  if (!commOk && state != ST_IDLE) {
    drive(0, 0);
    applyDrive(now);
    roller(false);
    setState(ST_IDLE);
    publishTask(now);
    return;
  }

  switch (state) {

  // ---------- 대기 ----------
  case ST_IDLE:
    drive(0, 0);
    roller(false);
    if (gaveUp) {   // 수거 포기 상태: 사람이 치워서 한동안 안 보일 때까지 대기
      if (now - lastSeenMs > GIVEUP_CLEAR_MS) { gaveUp = false; Serial.println(F("포기 해제")); }
      break;
    }
    if (fresh && seen) { attempts = 0; setState(ST_APPROACH); }
    break;

  // ---------- 접근 ----------
  case ST_APPROACH:
    if (turning) {                                       // 회전 펄스 진행 중
      unsigned long t = now - turnStart;
      if (t < TURN_PULSE_MS) break;                      //   돌고
      if (t < TURN_PULSE_MS + TURN_SETTLE_MS) { drive(0, 0); break; }   //   멈춰서 화면 갱신 대기
      turning = false;
    }

    if (!seen) {                                         // 카메라가 보낸 정지를 그대로 유지
      drive(0, 0);
      okCount = 0;
      if (now - lastSeenMs > LOST_GRACE_MS) setState(ST_IDLE);
      break;
    }

    if (!fresh) break;                                   // 새 값이 왔을 때만 판단
    if (cmd != CMD_OKAY) okCount = 0;
    switch (cmd) {
      case CMD_LEFT:     startTurn(-TURN_SPEED,  TURN_SPEED); break;
      case CMD_RIGHT:    startTurn( TURN_SPEED, -TURN_SPEED); break;
      case CMD_STRAIGHT: drive( FWD_SPEED,  FWD_SPEED);       break;
      case CMD_BACK:     drive(-BACK_SPEED, -BACK_SPEED);     break;
      case CMD_OKAY:
        drive(0, 0);
        if (++okCount >= OK_CONFIRM) {
          attempts++;
          Serial.print(F(">> 정렬 완료, 수거 시도 "));
          Serial.println(attempts);
          setState(ST_PICK_SPINUP);
        }
        break;
    }
    break;

  // ---------- 수거 시퀀스: 여기서는 비전 값을 보지 않는다 (사라지는 게 정상) ----------
  case ST_PICK_SPINUP:                    // 정지 + 롤러 가동
    drive(0, 0);
    roller(true);
    if (now - stateStart >= ROLLER_SPINUP_MS) setState(ST_PICK_PUSH);
    break;

  case ST_PICK_PUSH:                      // 롤러 돌리면서 살짝 전진 -> 위치 오차 여유
    drive(PUSH_SPEED, PUSH_SPEED);
    if (now - stateStart >= PUSH_MS) setState(ST_PICK_HOLD);
    break;

  case ST_PICK_HOLD:                      // 멈춘 채 롤러 계속 -> 완전히 끌어올리기
    drive(0, 0);
    if (now - stateStart >= ROLLER_HOLD_MS) { roller(false); setState(ST_PICK_RETURN); }
    break;

  case ST_PICK_RETURN:                    // 밀고 들어간 만큼 후진 -> 카메라 시야를 원래 자리로
    drive(-PUSH_SPEED, -PUSH_SPEED);      //   (남은 게 있으면 확인 단계에서 보이도록)
    if (now - stateStart >= PUSH_MS) { drive(0, 0); setState(ST_VERIFY); }
    break;

  // ---------- 수거 확인 ----------
  case ST_VERIFY:
    drive(0, 0);
    if (now - stateStart < VERIFY_WAIT_MS) break;          // 화면 안정 대기
    if (fresh && seen) seenCount++;
    if (now - stateStart < VERIFY_WAIT_MS + VERIFY_MS) break;

    if (seenCount < VERIFY_SEEN_MIN) {
      Serial.println(F(">> 수거 성공 (화면에서 사라짐 = 정상)"));
      setState(ST_IDLE);
    } else if (attempts < MAX_ATTEMPTS) {
      Serial.println(F(">> 아직 남아 있음 -> 재시도"));
      setState(ST_APPROACH);
    } else {
      Serial.println(F(">> 재시도 초과 -> 정지. 사람이 확인 필요"));
      gaveUp = true;
      setState(ST_IDLE);
    }
    break;
  }
  applyDrive(millis());
  publishTask(millis());
}
