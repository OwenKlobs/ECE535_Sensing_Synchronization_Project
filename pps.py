#!/usr/bin/env python3
"""Start or stop the 1 Hz ground-truth pulse on Pi GPIO18 using hardware PWM.

The pulse comes from the Pi's PWM hardware, so its timing doesn't depend on Python
or Linux scheduling. Both ESP32s get the same physical edge, which is why it can be
used as ground truth.

One-time setup: add this line to /boot/firmware/config.txt (/boot/config.txt on
older Raspberry Pi OS), then reboot:
dtoverlay=pwm,pin=18,func=2

Usage:
sudo python3 pps.py start (1 Hz, 100 ms high)
sudo python3 pps.py stop
"""
import glob
import os
import sys
import time

PERIOD_NS = 1_000_000_000
DUTY_NS = 100_000_000


def write(path, value):
    with open(path, "w") as f:
        f.write(str(value))


def find_chip():
    chips = sorted(glob.glob("/sys/class/pwm/pwmchip*"))
    if not chips:
        sys.exit("No PWM chip found. Add dtoverlay=pwm,pin=18,func=2 to config.txt and reboot.")
    return chips[0]


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("start", "stop"):
        sys.exit(__doc__)
    chip = find_chip()
    pwm = os.path.join(chip, "pwm0")
    if not os.path.exists(pwm):
        write(os.path.join(chip, "export"), 0)
        time.sleep(0.2) # give udev time to create the files

    if sys.argv[1] == "start":
        write(os.path.join(pwm, "enable"), 0)
        write(os.path.join(pwm, "duty_cycle"), 0) # duty must never exceed period
        write(os.path.join(pwm, "period"), PERIOD_NS)
        write(os.path.join(pwm, "duty_cycle"), DUTY_NS)
        write(os.path.join(pwm, "enable"), 1)
        print("PPS running on GPIO18: 1 Hz, 100 ms pulse")
    else:
        write(os.path.join(pwm, "enable"), 0)
        print("PPS stopped")


if __name__ == "__main__":
    main()
