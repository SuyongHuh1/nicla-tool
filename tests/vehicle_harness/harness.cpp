// Runs the real vehicle sketch on a PC for closed-loop tests.
// Build: g++ -shared -fPIC -O1 -I tests/vehicle_harness tests/vehicle_harness/harness.cpp -o harness.so
// The sketch is #included unchanged; tests drive it through the C API below.
#include "Arduino.h"

static unsigned long g_now = 0;
static int g_pin[32];
static int g_pwm[32];
static unsigned char g_rx[256];
static int g_rx_head = 0, g_rx_tail = 0;

unsigned long millis() { return g_now; }
void pinMode(int, int) {}
void digitalWrite(int pin, int value) { if (pin >= 0 && pin < 32) g_pin[pin] = value ? 1 : 0; }
void analogWrite(int pin, int value) { if (pin >= 0 && pin < 32) g_pwm[pin] = value; }

int HarnessSerial::available() { return (g_rx_head - g_rx_tail + 256) % 256; }
int HarnessSerial::read() {
  if (g_rx_head == g_rx_tail) return -1;
  int c = g_rx[g_rx_tail];
  g_rx_tail = (g_rx_tail + 1) % 256;
  return c;
}
UsbSerial Serial;
HarnessSerial Serial1;

#include "../../vehicle/motor_drive/motor_drive.ino"

static int wheel(int en, int a, int b) {
  if (!g_pin[STBY_PIN]) return 0;          // TB6612 in standby: no wheel moves
  int dir = g_pin[a] - g_pin[b];
  return dir * g_pwm[en];
}

extern "C" {
void veh_setup(unsigned long now) {
  for (int i = 0; i < 32; i++) g_pin[i] = g_pwm[i] = 0;
  g_rx_head = g_rx_tail = 0;
  g_now = now;
  state = ST_IDLE; sig = SIG_STOP; lastRxMs = 0; sigSince = 0;
  pulsing = false; seenCount = 0; attempts = 0; gaveUp = false;
  setup();
}
void veh_feed(const char* bytes) {
  for (; *bytes; bytes++) {
    g_rx[g_rx_head] = (unsigned char)*bytes;
    g_rx_head = (g_rx_head + 1) % 256;
  }
}
void veh_loop(unsigned long now) { g_now = now; loop(); }
int veh_left() { return wheel(ENA, IN1, IN2); }
int veh_right() { return wheel(ENB, IN3, IN4); }
int veh_state() { return (int)state; }
int veh_roller() {   // BLC-20R4 runs with speed > 0 and the brake released
  return g_pwm[ROLLER_PWM] > 0 && g_pin[ROLLER_BRAKE] != (BRAKE_ON_LEVEL ? 1 : 0);
}
int veh_attempts() { return attempts; }
}
