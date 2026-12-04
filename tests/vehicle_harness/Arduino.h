// Minimal Arduino API so vehicle/motor_drive/motor_drive.ino compiles on a PC.
// Used only by tests/vehicle_harness/harness.cpp.
#pragma once
#include <stdint.h>
#include <stdlib.h>

#define OUTPUT 1
#define HIGH 1
#define LOW 0
#define F(x) (x)
static const uint8_t A0 = 14, A1 = 15, A2 = 16, A3 = 17, A4 = 18, A5 = 19;   // UNO numbering

template <class T> T constrain(T v, T lo, T hi) { return v < lo ? lo : (v > hi ? hi : v); }

unsigned long millis();
void pinMode(int pin, int mode);
void digitalWrite(int pin, int value);
void analogWrite(int pin, int value);

// Bytes fed by the test arrive on the vision port (SoftwareSerial / Serial1).
struct HarnessSerial {
  void begin(long) {}
  int available();
  int read();
  void print(const char*) {}
  void print(int) {}
  void println(const char*) {}
  void println(int) {}
};
// USB serial: log output only, never receives in tests.
struct UsbSerial {
  void begin(long) {}
  int available() { return 0; }
  int read() { return -1; }
  void print(const char*) {}
  void print(int) {}
  void println(const char*) {}
  void println(int) {}
};
extern UsbSerial Serial;
extern HarnessSerial Serial1;
