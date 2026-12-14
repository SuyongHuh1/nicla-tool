/*
  Rollie Paw 이동부 + 롤러부 (비전 연동판)
    move_test.ino(이동부/롤러부 시험 코드)의 동작과 튜닝값을 그대로 쓰고,
    동작 이름을 Nicla Vision(v4) 출력 신호에 맞춤.

  비전 -> 우노 : Nicla UART4 TX(PB9, 헤더 'SDA' 표기 핀) -> 우노 A0, GND 공통, 9600bps
                "<숫자>\n" 형식. 값이 바뀌면 즉시, 아니면 100ms마다 재전송.
                수신 방어: 줄바꿈 사이의 숫자 한 글자만 받음, 4(후진)는 정지로 처리,
                정지가 아닌 새 명령은 연속 SIG_CONFIRM번 와야 실행 (정지는 즉시)

    신호 | Nicla 이름 | 이 보드의 동작
    -----+------------+-------------------------------------------------------
     0   | stop       | 정지 (안 보임/대기)
     1   | left       | 좌회전 펄스 (LEFT_SPEED, LEFT_MS) -> 멈춰서 화면 갱신 대기
     2   | right      | 우회전 펄스 (RIGHT_SPEED, RIGHT_MS) -> 멈춰서 화면 갱신 대기
     3   | forward    | 전진 (FWD_SPEED). forward가 오는 동안 계속, 다른 신호 오면 즉시 정지
     4   | backward   | 후진 펄스 (BACK_SPEED, BACK_MS) -> 멈춰서 화면 갱신 대기
     5   | arrived    | 연속 OK_CONFIRM번 오면 수거: 롤러 가동 -> 전진+롤러 -> 롤러 정지
                        -> 원위치 후진 -> 사라졌는지 확인(남아 있으면 재시도)

  안전
    - 비전 신호가 COMM_TIMEOUT_MS 동안 안 오면 바퀴/롤러 모두 정지 (선 빠짐, Nicla 리셋 대비)
    - 시리얼 모니터(115200)에서 아무 키 = 비상정지, 'g' = 다시 시작
    - VISION_TEST 1 로 바꾸면 Nicla 없이 시리얼 모니터에 0~5를 입력해 동작 시험 가능

  이동부: L293D + TT 모터 4개 / 롤러부: BLC-20R4(Ext 모드) + PGM36
*/
#include <SoftwareSerial.h>

// =====================================================================
//  ▼▼▼ 튜닝값 (move_test.ino와 같은 이름/값) ▼▼▼
// =====================================================================
//  속도: 0~255 (L293D는 150 이상 권장) / 시간: ms

const int  FWD_SPEED   = 180;   // 전진 속도 (forward)

const int  LEFT_SPEED  = 220;   // 좌회전 속도 (left: 왼쪽 뒤로, 오른쪽 앞으로)
const long LEFT_MS     = 200;   // 좌회전 한 번의 시간

const int  RIGHT_SPEED = 220;   // 우회전 속도 (right)
const long RIGHT_MS    = 200;   // 우회전 한 번의 시간

const int  BACK_SPEED  = 180;   // 후진 속도 (backward)
const long BACK_MS     = 400;   // 후진 한 번의 시간

// --- 롤러부 (BLC-20R4 PWM 입력, 0~255) ---
const int  ROLLER_SPEED     = 80;    // 롤러 속도 (move_test 5번 '롤러 단독'과 같은 값)
const long ROLLER_MS        = 400;   // move_test 5번 '롤러 단독' 유지 시간 (아래 FR_MS 계산에 씀)

// 수거 = move_test 6번 '전진 + 롤러'
const int  FR_DRIVE_SPEED   = 180;            // 수거하며 전진하는 속도
const int  FR_ROLLER_SPEED  = ROLLER_SPEED;   // 수거 중 롤러 속도 = 롤러 단독 속도
const long FR_MS            = 2 * ROLLER_MS;  // 수거 중 전진+롤러 가동 시간 = 2배 (800ms)

const long ROLLER_RAMP_MS   = 600;   // 롤러 가속/감속 시간 (급출발 방지)
const long ROLLER_LEAD_MS   = 300;   // 전진 전에 롤러를 먼저 돌리는 시간
const bool ROLLER_DIR_LOW   = true;  // 벨트가 반대로 감기면 false/true 바꿈

const int  KICK_PWM    = 255;   // 출발 순간 최대 출력 (정지 마찰 끊기)
const long KICK_MS     = 40;    // 그 시간. 0이면 사용 안 함

// 바퀴가 반대로 돌면 해당 쪽을 -1로
const int  LEFT_SIGN   = 1;
const int  RIGHT_SIGN  = 1;

// --- 비전 연동 ---
const long VISION_SETTLE_MS = 450;   // 회전/후진 펄스 뒤 멈춰서 기다리는 시간
                                     // (Nicla는 몇 프레임 연속 확인 후 신호를 바꾸므로 약 0.4초 늦음)
const int  OK_CONFIRM       = 3;     // arrived가 연속 n번 와야 수거 시작 (100ms 간격 -> 약 0.3초)
const long COMM_TIMEOUT_MS  = 500;   // 신호가 이 시간 이상 끊기면 정지 (Nicla 재전송 100ms의 5배)
const bool RETURN_AFTER_PICK = true; // 수거 후 밀고 들어간 만큼 후진 (남은 게 있으면 카메라에 다시 보이게)

const long VERIFY_WAIT_MS   = 800;   // 수거 후 화면이 새로 채워질 때까지 대기
const long VERIFY_MS        = 1000;  // 이 시간 동안
const int  VERIFY_SEEN_MIN  = 3;     //   n번 이상 보이면 '아직 남음' -> 재시도
const int  MAX_ATTEMPTS     = 3;     // 한 배설물당 최대 수거 시도
const long GIVEUP_CLEAR_MS  = 2000;  // 포기 후 이 시간 동안 안 보이면(사람이 치움) 다시 작동

// 수신 방어 (통신선 잡음이 명령이 되지 않게)
const bool ALLOW_BACKWARD   = false; // Nicla v4 롤러 모드는 후진(4)을 보내지 않음 -> 4가 오면 잡음으로 보고 정지
const int  SIG_CONFIRM      = 2;     // 정지가 아닌 새 명령은 같은 값이 연속 n번 와야 실행 (정지는 즉시)

#define VISION_TEST 0                // 1: Nicla 없이 시리얼 모니터에 0~5 입력으로 시험
// =====================================================================
//  ▲▲▲ 여기까지 ▲▲▲
// =====================================================================

// 핀 (L293D) - move_test.ino와 동일
const int ENA = 5, IN1 = 7, IN2 = 8;    // 왼쪽  : L293D 1, 2, 7번 핀
const int ENB = 6, IN3 = 9, IN4 = 10;   // 오른쪽: L293D 9, 10, 15번 핀
// 핀 (BLC-20R4) - move_test.ino와 동일
const int BLC_PWM = 3;   // PWM 입력 (D3-GND 풀다운 1k 권장)
const int BLC_DIR = 4;   // J3 DIR (3.3V 풀업 입력 -> 오픈드레인으로만 구동)
const int BLC_BRK = 2;   // J4 Brk (항상 해제 = High)
// 핀 (비전)
const int VISION_RX = A0;          // Nicla PB9(TX) 연결
const int VISION_TX_UNUSED = A1;   // SoftwareSerial이 요구하는 TX 핀 (배선하지 않음)

// 신호 번호 (Nicla approach_control.py와 반드시 같게)
enum : uint8_t { SIG_STOP = 0, SIG_LEFT = 1, SIG_RIGHT = 2, SIG_FORWARD = 3, SIG_BACKWARD = 4, SIG_ARRIVED = 5 };
const char* const SIG_NAME[] = {"stop", "left", "right", "forward", "backward", "arrived"};

enum State : uint8_t {
  ST_TRACK,                        // 비전 신호대로 이동
  ST_TURN, ST_BACK,                // 펄스 이동 + 멈춰서 화면 갱신 대기
  ST_PICK_RAMP_UP, ST_PICK_LEAD, ST_PICK_PUSH, ST_PICK_RAMP_DOWN, ST_PICK_RETURN,   // 수거 (비전 무시)
  ST_VERIFY,                       // 수거 확인
  ST_GAVE_UP,                      // 재시도 초과 -> 사람이 치울 때까지 대기
  ST_HALT                          // 비상정지 ('g'로 해제)
};
const char* const STATE_NAME[] = {
  "TRACK", "TURN", "BACK", "PICK_RAMP_UP", "PICK_LEAD", "PICK_PUSH", "PICK_RAMP_DOWN", "PICK_RETURN",
  "VERIFY", "GAVE_UP", "HALT"
};

State state = ST_TRACK;
unsigned long stateStart = 0;
long pulseMs = 0;

uint8_t sig = SIG_STOP;            // 가장 최근 비전 신호
unsigned long lastRxMs = 0;        // 가장 최근 수신 시각
unsigned long lastSeenMs = 0;      // 마지막으로 배설물이 보인(stop 아닌) 시각
int okCount = 0, seenCount = 0, attempts = 0;
bool commLost = true;

// ================= 모터 / 롤러 =================
void driveRaw(int L, int R) {
  digitalWrite(IN1, L > 0); digitalWrite(IN2, L < 0); analogWrite(ENA, abs(L));
  digitalWrite(IN3, R > 0); digitalWrite(IN4, R < 0); analogWrite(ENB, abs(R));
}

// 3.3V 풀업 입력용: LOW는 GND로 당기고, HIGH는 핀을 놓아 BLC 풀업에 맡김 (5V를 넣지 않음)
void openDrain(int pin, bool low) {
  if (low) { digitalWrite(pin, LOW); pinMode(pin, OUTPUT); }
  else     { pinMode(pin, INPUT); }
}

int rollerNow = 0;
void rollerRaw(int pwm) {
  pwm = constrain(pwm, 0, 255);
  if (pwm == rollerNow) return;
  rollerNow = pwm;
  openDrain(BLC_DIR, ROLLER_DIR_LOW);
  analogWrite(BLC_PWM, rollerNow);
}

// drive(): 목표 속도만 정하고, 실제 출력은 loop 끝의 applyDrive()가 함.
// 한쪽 바퀴가 멈춰 있다가 출발하거나 방향을 바꾸면 KICK_MS 동안 KICK_PWM으로 출발 (move_test와 같은 킥)
int wantL = 0, wantR = 0;
unsigned long kickL = 0, kickR = 0;   // 킥 시작 시각 (0 = 킥 없음)
int sgn(int v) { return (v > 0) - (v < 0); }

void drive(int L, int R) {   // -255~255, 음수 = 뒤로
  L = constrain(L * LEFT_SIGN, -255, 255);
  R = constrain(R * RIGHT_SIGN, -255, 255);
  unsigned long now = millis() | 1;
  if (!L) kickL = 0; else if (sgn(L) != sgn(wantL)) kickL = now;
  if (!R) kickR = 0; else if (sgn(R) != sgn(wantR)) kickR = now;
  wantL = L; wantR = R;
}

void applyDrive(unsigned long now) {
  if (kickL && now - kickL >= (unsigned long)KICK_MS) kickL = 0;
  if (kickR && now - kickR >= (unsigned long)KICK_MS) kickR = 0;
  driveRaw(kickL && KICK_MS > 0 ? sgn(wantL) * KICK_PWM : wantL,
           kickR && KICK_MS > 0 ? sgn(wantR) * KICK_PWM : wantR);
}

void stopAll() { drive(0, 0); applyDrive(millis()); rollerRaw(0); }

void setState(State s) {
  state = s;
  stateStart = millis();
  okCount = 0;
  seenCount = 0;
  Serial.print(F("[STATE] "));
  Serial.println(STATE_NAME[s]);
}

// ================= 비전 신호 =================
// 시리얼 모니터 입력용: '0'~'5' 문자만 받는다
bool parseSig(int raw, uint8_t &out) {
  if (raw < '0' || raw > '5') return false;
  out = (uint8_t)(raw - '0');
  return true;
}

// ---- Nicla 수신 방어 (VISION_TEST 0일 때 사용) ----
// 1) 틀: "\n" 바로 뒤의 숫자 한 글자 + "\n" 만 신호로 인정. 그 외 바이트가 끼면 그 틀은 버림
//    (값 0x00~0x05 같은 날 바이트는 더 이상 신호가 아님)
// 2) 후진: ALLOW_BACKWARD가 false면 4는 정지로 바꿈 ('0'과 '4'는 비트 하나 차이)
// 3) 확인: 정지는 즉시 따르고, 다른 값으로 바꾸는 건 같은 값이 SIG_CONFIRM번 연속 와야 함
//    확인 중에는 지금까지의 신호를 그대로 유지 (통신은 살아 있는 것으로 침)
bool frameReady = true;          // 직전 바이트가 줄바꿈이었나 (처음은 true)
int  frameDigit = -1;            // 틀 안에서 받은 숫자, 없으면 -1
uint8_t accepted = SIG_STOP;     // 확인된 신호
uint8_t candidate = SIG_STOP;    // 확인 중인 새 신호
int  candidateN = 0;

// 바이트 하나를 넣고, 완성된 틀이 있으면 true + 이번에 따를 신호를 out에
bool feedVision(int c, uint8_t &out) {
  if (c == '\n') {
    int d = frameDigit;
    frameDigit = -1;
    frameReady = true;
    if (d < 0) return false;
    uint8_t v = (uint8_t)d;
    if (v == SIG_BACKWARD && !ALLOW_BACKWARD) v = SIG_STOP;
    if (v == SIG_STOP || v == accepted) {
      accepted = v; candidateN = 0;
    } else if (v == candidate && candidateN > 0) {
      if (++candidateN >= SIG_CONFIRM) { accepted = v; candidateN = 0; }
    } else {
      candidate = v; candidateN = 1;
      if (SIG_CONFIRM <= 1) { accepted = v; candidateN = 0; }
    }
    out = accepted;
    return true;
  }
  if (c == '\r') return false;                       // CRLF도 허용
  if (frameReady && frameDigit < 0 && c >= '0' && c <= '5') {
    frameDigit = c - '0';
    frameReady = false;
    return false;
  }
  frameDigit = -1;                                   // 틀이 깨짐: 다음 줄바꿈까지 버림
  frameReady = false;
  return false;
}

#if VISION_TEST
// 시리얼 모니터에 입력한 마지막 숫자를 Nicla처럼 100ms마다 보냄. 숫자/g 외의 키 = 비상정지
bool readVision(uint8_t &out) {
  static uint8_t held = SIG_STOP;
  static unsigned long last = 0;
  while (Serial.available()) {
    int k = Serial.read();
    uint8_t v;
    if (parseSig(k, v)) held = v;
    else if (k == 'g') { if (state == ST_HALT) setState(ST_TRACK); }
    else if (k != '\n' && k != '\r') { held = SIG_STOP; if (state != ST_HALT) setState(ST_HALT); }
  }
  if (millis() - last < 100) return false;
  last = millis();
  out = held;
  return true;
}
void checkKeys() {}
#else
SoftwareSerial vision(VISION_RX, VISION_TX_UNUSED);
bool readVision(uint8_t &out) {
  bool got = false;
  while (vision.available()) {
    uint8_t v;
    if (feedVision(vision.read(), v)) { out = v; got = true; }
  }
  return got;
}
// 시리얼 모니터: 아무 키 = 비상정지, 'g' = 다시 시작 (move_test와 같은 사용법)
void checkKeys() {
  while (Serial.available()) {
    int k = Serial.read();
    if (k == 'g') { if (state == ST_HALT) setState(ST_TRACK); }
    else if (k != '\n' && k != '\r' && state != ST_HALT) setState(ST_HALT);
  }
}
#endif

// ================= setup =================
void setup() {
  int pins[] = {ENA, IN1, IN2, ENB, IN3, IN4};
  for (int p : pins) pinMode(p, OUTPUT);
  pinMode(BLC_PWM, OUTPUT);
  openDrain(BLC_BRK, false);          // 브레이크 해제
  rollerNow = -1;                     // 처음 한 번은 반드시 출력
  stopAll();
  Serial.begin(115200);
#if !VISION_TEST
  vision.begin(9600);
#endif
  Serial.println(F("Rollie Paw 이동부+롤러부 (비전 A0). 아무 키 = 정지, g = 다시 시작. BLC 스위치는 Ext"));
  setState(ST_TRACK);
}

// ================= loop =================
void loop() {
  unsigned long now = millis();
  checkKeys();

  uint8_t v;
  bool fresh = readVision(v);
  if (fresh) {
    if (v != sig) { Serial.print(F("[VISION] ")); Serial.println(SIG_NAME[v]); }
    sig = v;
    lastRxMs = now;
    if (v != SIG_STOP) lastSeenMs = now;
  }

  if (state == ST_HALT) { stopAll(); return; }

  // 통신 끊김: 무엇을 하고 있었든 바퀴/롤러 정지 (수거 중이어도 중단)
  if (now - lastRxMs >= (unsigned long)COMM_TIMEOUT_MS) {
    if (!commLost) { Serial.println(F("[VISION] 신호 끊김 -> 정지")); commLost = true; }
    stopAll();
    if (state != ST_TRACK && state != ST_GAVE_UP) setState(ST_TRACK);
    return;
  }
  commLost = false;

  unsigned long t = now - stateStart;
  switch (state) {

  // ---------- 비전 신호대로 이동 (새 신호가 왔을 때만 판단) ----------
  case ST_TRACK:
    rollerRaw(0);
    if (now - lastSeenMs > (unsigned long)GIVEUP_CLEAR_MS) attempts = 0;   // 한동안 안 보이면 새 배설물
    if (!fresh) break;
    if (sig != SIG_ARRIVED) okCount = 0;
    switch (sig) {
      case SIG_STOP:     drive(0, 0); break;
      case SIG_FORWARD:  drive(FWD_SPEED, FWD_SPEED); break;
      case SIG_LEFT:     drive(-LEFT_SPEED, LEFT_SPEED);    pulseMs = LEFT_MS;  setState(ST_TURN); break;
      case SIG_RIGHT:    drive(RIGHT_SPEED, -RIGHT_SPEED);  pulseMs = RIGHT_MS; setState(ST_TURN); break;
      case SIG_BACKWARD: drive(-BACK_SPEED, -BACK_SPEED);   pulseMs = BACK_MS;  setState(ST_BACK); break;
      case SIG_ARRIVED:
        drive(0, 0);
        if (++okCount >= OK_CONFIRM) {
          attempts++;
          Serial.print(F(">> 롤러 정렬 완료, 수거 시도 "));
          Serial.println(attempts);
          setState(ST_PICK_RAMP_UP);
        }
        break;
    }
    break;

  // ---------- 회전/후진 펄스: 움직이고 -> 멈춰서 화면 갱신 대기 (이 동안 신호 무시) ----------
  case ST_TURN:
  case ST_BACK:
    if (t >= (unsigned long)pulseMs) drive(0, 0);
    if (t >= (unsigned long)(pulseMs + VISION_SETTLE_MS)) setState(ST_TRACK);
    break;

  // ---------- 수거 (move_test 6번 '전진+롤러'). 배설물이 사라지는 게 정상이라 비전 무시 ----------
  case ST_PICK_RAMP_UP:                 // 정지한 채 롤러 서서히 가동
    drive(0, 0);
    rollerRaw((long)FR_ROLLER_SPEED * min(t, (unsigned long)ROLLER_RAMP_MS) / ROLLER_RAMP_MS);
    if (t >= (unsigned long)ROLLER_RAMP_MS) setState(ST_PICK_LEAD);
    break;

  case ST_PICK_LEAD:                    // 롤러 먼저 돌리기
    rollerRaw(FR_ROLLER_SPEED);
    if (t >= (unsigned long)ROLLER_LEAD_MS) setState(ST_PICK_PUSH);
    break;

  case ST_PICK_PUSH:                    // 롤러 돌리면서 전진 (FR_MS)
    rollerRaw(FR_ROLLER_SPEED);
    drive(FR_DRIVE_SPEED, FR_DRIVE_SPEED);
    if (t >= (unsigned long)FR_MS) { drive(0, 0); setState(ST_PICK_RAMP_DOWN); }
    break;

  case ST_PICK_RAMP_DOWN:               // 바퀴 정지, 롤러 서서히 감속
    drive(0, 0);
    rollerRaw((long)FR_ROLLER_SPEED * (ROLLER_RAMP_MS - min(t, (unsigned long)ROLLER_RAMP_MS)) / ROLLER_RAMP_MS);
    if (t >= (unsigned long)ROLLER_RAMP_MS) {
      rollerRaw(0);
      setState(RETURN_AFTER_PICK ? ST_PICK_RETURN : ST_VERIFY);
    }
    break;

  case ST_PICK_RETURN:                  // 밀고 들어간 만큼 후진 -> 카메라 시야를 원래 자리로
    drive(-FR_DRIVE_SPEED, -FR_DRIVE_SPEED);
    if (t >= (unsigned long)FR_MS) { drive(0, 0); setState(ST_VERIFY); }
    break;

  // ---------- 수거 확인 ----------
  case ST_VERIFY:
    drive(0, 0);
    if (t < (unsigned long)VERIFY_WAIT_MS) break;               // 화면 안정 대기
    if (fresh && sig != SIG_STOP) seenCount++;
    if (t < (unsigned long)(VERIFY_WAIT_MS + VERIFY_MS)) break;
    if (seenCount < VERIFY_SEEN_MIN) {
      Serial.println(F(">> 수거 성공 (화면에서 사라짐)"));
      attempts = 0;
      setState(ST_TRACK);
    } else if (attempts < MAX_ATTEMPTS) {
      Serial.println(F(">> 아직 남아 있음 -> 다시 접근"));
      setState(ST_TRACK);
    } else {
      Serial.println(F(">> 재시도 초과 -> 정지. 사람이 확인 필요"));
      setState(ST_GAVE_UP);
    }
    break;

  case ST_GAVE_UP:                      // 사람이 치워서 한동안 안 보일 때까지 대기
    drive(0, 0);
    if (now - lastSeenMs > (unsigned long)GIVEUP_CLEAR_MS) { attempts = 0; setState(ST_TRACK); }
    break;

  default:
    break;
  }
  applyDrive(millis());
}
