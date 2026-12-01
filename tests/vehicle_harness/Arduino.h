// Minimal Arduino API so vehicle/motor_drive/motor_drive.ino compiles on a PC.
// Used only by tests/vehicle_harness/harness.cpp.
#pragma once
#include <stdint.h>
#include <stdlib.h>

#define OUTPUT 1
#define HIGH 1
#define LOW 0
#define F(x) (x)

template <class T> T constrain(T v, T lo, T hi) { return v < lo ? lo : (v > hi ? hi : v); }

unsigned long millis();
void pinMode(int pin, int mode);
void digitalWrite(int pin, int value);
void analogWrite(int pin, int value);

struct HarnessSerial {
  void begin(long) {}
  int available();
  int read();
  void print(const char*) {}
  void print(int) {}
  void println(const char*) {}
  void println(int) {}
};
extern HarnessSerial Serial;
