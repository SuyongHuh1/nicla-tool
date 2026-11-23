"""Run in OpenMV IDE. External white LED driver on D0; not the status LED."""
import time
import camlib

LED_PIN = "D0"
ACTIVE_HIGH = True
CYCLES = 10

def main():
    light = camlib.Illuminator(LED_PIN, active_high=ACTIVE_HIGH)
    try:
        if not light.available():
            raise RuntimeError("External LED pin unavailable: " + LED_PIN)
        for i in range(CYCLES):
            light.set(True)
            print("LED ON", i + 1)
            time.sleep_ms(1000)
            light.set(False)
            print("LED OFF", i + 1)
            time.sleep_ms(1000)
        print("Done. LED OFF. Check actual illumination, not just this log.")
    finally:
        light.set(False)

main()
