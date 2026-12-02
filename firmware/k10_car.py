"""DFR0548 motor output on the K10's existing hardware I²C bus."""

ADDRESS = 0x40
MODE1 = 0x00
MODE2 = 0x01
PRESCALE = 0xFE
CHANNEL_0 = 0x06
FULL_OFF = bytes((0, 0, 0, 0x10))
ALL_OFF = FULL_OFF * 8
MAX_DUTY = 50
MAX_PULSE_MS = 600


def motor_pattern(speeds):
    if not isinstance(speeds, (list, tuple)) or len(speeds) != 4:
        raise ValueError("需要 M1–M4 四路速度")
    output = bytearray()
    # PCA9685 pairs 0/1, 2/3, 4/5 and 6/7 correspond to M4 through M1.
    for speed in reversed(speeds):
        if type(speed) is not int or abs(speed) > MAX_DUTY:
            raise ValueError("电机速度必须为 -50 到 50 的整数")
        duty = abs(speed) * 4096 // 100
        pwm = bytes((0, 0, duty & 0xff, duty >> 8))
        output.extend((FULL_OFF + pwm) if speed > 0 else (pwm + FULL_OFF) if speed < 0 else FULL_OFF * 2)
    return output


class MotorBoard:
    def __init__(self, bus, sleep_ms):
        self.bus = bus
        self.sleep_ms = sleep_ms

    def status(self):
        try:
            mode = self.bus.readfrom_mem(ADDRESS, MODE1, 1)[0]
        except OSError:
            return {"detected": False, "address": "0x40", "stopped": None}
        stopped = None
        if mode & 0x20:
            stopped = self.bus.readfrom_mem(ADDRESS, CHANNEL_0, 32) == ALL_OFF
        return {"detected": True, "address": "0x40", "stopped": stopped}

    def initialize_stopped(self):
        self.bus.writeto_mem(ADDRESS, MODE1, b"\x30")
        self.bus.writeto_mem(ADDRESS, CHANNEL_0, ALL_OFF)
        self.bus.writeto_mem(ADDRESS, MODE2, b"\x04")
        self.bus.writeto_mem(ADDRESS, PRESCALE, b"\x79")
        self.bus.writeto_mem(ADDRESS, MODE1, b"\x20")
        self.sleep_ms(5)

    def stop(self):
        try:
            self.bus.writeto_mem(ADDRESS, MODE1, b"\x20")
            self.bus.writeto_mem(ADDRESS, CHANNEL_0, ALL_OFF)
            if self.bus.readfrom_mem(ADDRESS, CHANNEL_0, 32) == ALL_OFF:
                return {"detected": True, "stopped": True}
        except OSError:
            pass
        raise RuntimeError("未能确认电机已停止，请关闭驱动板电源")

    def pulse(self, speeds, duration, keep_running=None):
        pattern = motor_pattern(speeds)
        if type(duration) is not int or not 1 <= duration <= MAX_PULSE_MS:
            raise ValueError("点动时长必须为 1–600 毫秒")
        if not any(speeds):
            return self.stop()
        elapsed = 0
        try:
            self.initialize_stopped()
            if keep_running is not None and not keep_running():
                raise RuntimeError("蓝牙已断开，未执行点动")
            self.bus.writeto_mem(ADDRESS, CHANNEL_0, pattern)
            if keep_running is None:
                self.sleep_ms(duration)
                elapsed = duration
            else:
                while elapsed < duration and keep_running():
                    interval = min(25, duration - elapsed)
                    self.sleep_ms(interval)
                    elapsed += interval
        finally:
            # A pulse completes on the K10 even if the computer loses USB.
            self.stop()
        return {"detected": True, "stopped": True, "motors": speeds, "duration_ms": elapsed, "interrupted": elapsed < duration}
