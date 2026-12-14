/*
  이동부 + 롤러부 시험
    1 전진 -> 2 좌회전 -> 3 우회전 -> 4 후진 -> 5 롤러 단독 -> 6 전진 + 롤러
  이동부: L293D + TT 모터 4개 / 롤러부: BLC-20R4(Ext 모드) + PGM36
  업로드 후 3초 뒤 1회 실행. 다시 하려면 시리얼 모니터(115200)에서 'g' 입력.
  시험 중 아무 키나 누르면 즉시 정지.
*/

// =====================================================================
//  ▼▼▼ 여기만 바꿔가면서 시험 ▼▼▼
// =====================================================================
//  속도: 0~255  (L293D는 낮으면 '삐-' 소리만 나고 안 돌 수 있음. 150 이상 권장)
//  시간: ms (1000 = 1초)

const int  FWD_SPEED   = 180;   // 전진 속도
const long FWD_MS      = 400;   // 전진 시간

const int  LEFT_SPEED  = 220;   // 좌회전 속도 (제자리 회전: 왼쪽 뒤로, 오른쪽 앞으로)
const long LEFT_MS     = 200;   // 좌회전 시간

const int  RIGHT_SPEED = 220;   // 우회전 속도
const long RIGHT_MS    = 200;   // 우회전 시간

const int  BACK_SPEED  = 180;   // 후진 속도
const long BACK_MS     = 400;   // 후진 시간

// --- 롤러부 (BLC-20R4 PWM 입력, 0~255) ---
const int  ROLLER_SPEED     = 80;    // 5번 롤러 단독 속도 (돌기 시작하는 값보다 조금 높게)
const long ROLLER_MS        = 400;  // 5번 롤러 단독 유지 시간

const int  FR_DRIVE_SPEED   = 180;   // 6번 전진 속도 (롤러와 함께)
const int  FR_ROLLER_SPEED  = 0;    // 6번 롤러 속도
const long FR_MS            = 400;  // 6번 전진 시간 (롤러가 먼저 돌기 시작한 뒤)

const long ROLLER_RAMP_MS   = 600;   // 롤러 가속/감속 시간 (급출발 방지)
const long ROLLER_LEAD_MS   = 300;   // 6번에서 롤러를 먼저 돌리는 시간
const bool ROLLER_DIR_LOW   = true; // 벨트가 반대로 감기면 true

const long PAUSE_MS    = 1000;  // 동작 사이 정지 시간 (각도/거리 재기 좋게)

const int  KICK_PWM    = 255;   // 출발 순간 최대 출력 (정지 마찰 끊기)
const long KICK_MS     = 40;    // 그 시간. 0이면 사용 안 함

// 바퀴가 반대로 돌면 해당 쪽을 -1로
const int  LEFT_SIGN   = 1;
const int  RIGHT_SIGN  = 1;
// =====================================================================
//  ▲▲▲ 여기까지 ▲▲▲
// =====================================================================

// 핀 (L293D)
const int ENA = 5, IN1 = 7, IN2 = 8;    // 왼쪽  : L293D 1, 2, 7번 핀
const int ENB = 6, IN3 = 9, IN4 = 10;   // 오른쪽: L293D 9, 10, 15번 핀
// 핀 (BLC-20R4)
const int BLC_PWM = 3;   // PWM 입력 (D3-GND 풀다운 1k 권장)
const int BLC_DIR = 4;   // J3 DIR (3.3V 풀업 입력 -> 오픈드레인으로만 구동)
const int BLC_BRK = 2;   // J4 Brk (항상 해제 = High)

bool aborted = false;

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
  rollerNow = constrain(pwm, 0, 255);
  openDrain(BLC_DIR, ROLLER_DIR_LOW);
  analogWrite(BLC_PWM, rollerNow);
}

void stopAll() { driveRaw(0, 0); rollerRaw(0); }

// 대기 중에도 키 입력이 들어오면 비상정지 (줄바꿈 문자는 무시)
bool waitMs(unsigned long ms) {
  unsigned long t0 = millis();
  while (millis() - t0 < ms) {
    if (Serial.available()) {
      char k = Serial.read();
      if (k != '\n' && k != '\r') aborted = true;
    }
    if (aborted) { stopAll(); return false; }
  }
  return true;
}

// L, R: -255~255 (음수 = 뒤로)
bool move(const __FlashStringHelper* name, int L, int R, unsigned long ms) {
  L = constrain(L * LEFT_SIGN, -255, 255);
  R = constrain(R * RIGHT_SIGN, -255, 255);
  Serial.print(name);
  Serial.print(F("  L=")); Serial.print(L);
  Serial.print(F(" R=")); Serial.print(R);
  Serial.print(F("  ")); Serial.print(ms); Serial.println(F(" ms"));

  if (KICK_MS > 0) {
    driveRaw(L > 0 ? KICK_PWM : (L < 0 ? -KICK_PWM : 0),
             R > 0 ? KICK_PWM : (R < 0 ? -KICK_PWM : 0));
    if (!waitMs(KICK_MS)) return false;
  }
  driveRaw(L, R);
  if (!waitMs(ms > (unsigned long)KICK_MS ? ms - KICK_MS : 0)) return false;
  stopAll();
  return waitMs(PAUSE_MS);
}

// 롤러를 현재 속도에서 target까지 ROLLER_RAMP_MS 동안 서서히 바꿈
bool rollerRamp(int target) {
  int from = rollerNow;
  const int steps = 20;
  for (int i = 1; i <= steps; i++) {
    rollerRaw(from + (target - from) * i / steps);
    if (!waitMs(ROLLER_RAMP_MS / steps)) return false;
  }
  return true;
}

bool rollerOnly() {
  Serial.print(F("5. 롤러 단독  PWM=")); Serial.print(ROLLER_SPEED);
  Serial.print(F("  ")); Serial.print(ROLLER_MS); Serial.println(F(" ms"));
  bool ok = rollerRamp(ROLLER_SPEED) && waitMs(ROLLER_MS) && rollerRamp(0);
  if (!ok) return false;
  stopAll();
  return waitMs(PAUSE_MS);
}

bool forwardWithRoller() {
  int L = constrain(FR_DRIVE_SPEED * LEFT_SIGN, -255, 255);
  int R = constrain(FR_DRIVE_SPEED * RIGHT_SIGN, -255, 255);
  Serial.print(F("6. 전진+롤러  L=")); Serial.print(L); Serial.print(F(" R=")); Serial.print(R);
  Serial.print(F("  롤러 PWM=")); Serial.print(FR_ROLLER_SPEED);
  Serial.print(F("  ")); Serial.print(FR_MS); Serial.println(F(" ms"));
  // 롤러 먼저 -> 전진 (킥 포함) -> 바퀴 정지 -> 롤러 감속
  if (!rollerRamp(FR_ROLLER_SPEED) || !waitMs(ROLLER_LEAD_MS)) return false;
  if (KICK_MS > 0) {
    driveRaw(L > 0 ? KICK_PWM : (L < 0 ? -KICK_PWM : 0), R > 0 ? KICK_PWM : (R < 0 ? -KICK_PWM : 0));
    if (!waitMs(KICK_MS)) return false;
  }
  driveRaw(L, R);
  if (!waitMs(FR_MS > (unsigned long)KICK_MS ? FR_MS - KICK_MS : 0)) return false;
  driveRaw(0, 0);
  if (!rollerRamp(0)) return false;
  stopAll();
  return waitMs(PAUSE_MS);
}

void runTest() {
  aborted = false;
  Serial.println(F("\n--- 시험 시작 ---"));
  bool ok = move(F("1. 전진  "),  FWD_SPEED,   FWD_SPEED,   FWD_MS)
         && move(F("2. 좌회전"), -LEFT_SPEED,  LEFT_SPEED,  LEFT_MS)
         && move(F("3. 우회전"),  RIGHT_SPEED, -RIGHT_SPEED, RIGHT_MS)
         && move(F("4. 후진  "), -BACK_SPEED, -BACK_SPEED,  BACK_MS)
         && rollerOnly()
         && forwardWithRoller();
  stopAll();
  Serial.println(ok ? F("--- 완료. 다시 하려면 'g' ---") : F("!! 비상정지. 다시 하려면 'g'"));
}

void setup() {
  int pins[] = {ENA, IN1, IN2, ENB, IN3, IN4};
  for (int p : pins) pinMode(p, OUTPUT);
  pinMode(BLC_PWM, OUTPUT);
  openDrain(BLC_BRK, false);          // 브레이크 해제
  stopAll();
  Serial.begin(115200);
  Serial.println(F("이동부+롤러부 시험. 3초 후 시작 (아무 키 = 정지). BLC 스위치는 Ext"));
  if (waitMs(3000)) runTest();
}

void loop() {
  if (!Serial.available()) return;
  char c = Serial.read();
  delay(50);
  while (Serial.available()) Serial.read();
  if (c == 'g') runTest();
}
