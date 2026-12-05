// USB-only LED control for the Nicla handheld liquid test. No motor outputs.
// P <pin1> <pin2 or -1> <active-high 0/1>, then 0 (off) or 1 (on).
#include <Arduino.h>
#include <stdio.h>
#include <string.h>

int firstPin = -1, secondPin = -1;
bool activeHigh = true, lightOn = false;
unsigned long onSince = 0;

void setLight(bool on) {
  if (firstPin < 0) return;
  const int level = (on == activeHigh) ? HIGH : LOW;
  digitalWrite(firstPin, level);
  if (secondPin >= 0) digitalWrite(secondPin, level);
  lightOn = on;
  if (on) onSince = millis();
}

bool usablePin(int pin) {
  return pin >= 2 && pin <= 13;
}

void command(const char *line) {
  if (strcmp(line, "?") == 0) {
    Serial.println(F("UNO LED READY"));
    return;
  }
  int a, b, polarity;
  char extra;
  if (sscanf(line, "P %d %d %d %c", &a, &b, &polarity, &extra) == 3
      && usablePin(a) && (b == -1 || usablePin(b)) && a != b
      && (polarity == 0 || polarity == 1)) {
    setLight(false);
    firstPin = a;
    secondPin = b;
    activeHigh = polarity == 1;
    // Set the inactive output latch before enabling the pin as an output.
    setLight(false);
    pinMode(firstPin, OUTPUT);
    if (secondPin >= 0) pinMode(secondPin, OUTPUT);
    Serial.println(F("UNO LED CONFIGURED"));
    return;
  }
  if (firstPin >= 0 && (line[0] == '0' || line[0] == '1') && line[1] == '\0') {
    setLight(line[0] == '1');
    Serial.println(lightOn ? F("UNO LED ON") : F("UNO LED OFF"));
    return;
  }
  Serial.println(F("ERR UNO: invalid command or pins"));
}

void setup() {
  Serial.begin(115200);
}

void loop() {
  static char line[32];
  static uint8_t length = 0;
  static bool overflow = false;
  if (lightOn && millis() - onSince >= 5000UL) setLight(false);
  while (Serial.available()) {
    const char c = Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      if (!overflow && length) {
        line[length] = '\0';
        command(line);
      }
      length = 0;
      overflow = false;
    } else if (length < sizeof(line) - 1) {
      line[length++] = c;
    } else {
      overflow = true;
    }
  }
}
