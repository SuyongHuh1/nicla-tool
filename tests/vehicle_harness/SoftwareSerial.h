// Test stand-in: every SoftwareSerial reads the harness RX buffer.
#pragma once
#include "Arduino.h"
struct SoftwareSerial : HarnessSerial {
  SoftwareSerial(int, int) {}
};
