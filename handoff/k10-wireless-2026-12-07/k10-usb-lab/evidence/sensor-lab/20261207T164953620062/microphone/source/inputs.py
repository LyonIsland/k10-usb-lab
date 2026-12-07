"""K10 board inputs over its shared I2C bus, with no sensor timer."""

import time
from machine import I2C, Pin

AHT20, LTR303, SC7A20, XL9555 = 0x38, 0x29, 0x19, 0x20
LIGHT_COEFFICIENTS = ((1.7743, 1.1059), (4.2785, -1.9548), (0.5926, 0.1185))


class ClimateBusy(ValueError):
    pass


def crc8(data):
    crc = 255
    for value in data:
        crc ^= value
        for _ in range(8):
            crc = ((crc << 1) ^ (0x31 if crc & 128 else 0)) & 255
    return crc


def climate_values(data):
    if len(data) != 7:
        raise ValueError('Incomplete AHT20 frame')
    if data[0] & 0x80:
        raise ClimateBusy('AHT20 conversion busy')
    if crc8(data[:6]) != data[6]:
        raise ValueError('AHT20 CRC mismatch')
    humidity = (data[1] << 12) | (data[2] << 4) | (data[3] >> 4)
    temperature = ((data[3] & 15) << 16) | (data[4] << 8) | data[5]
    return round(temperature * 200 / 1048576 - 50, 2), round(humidity * 100 / 1048576, 2)


def light_value(data):
    ch1 = data[0] | (data[1] << 8)
    ch0 = data[2] | (data[3] << 8)
    ratio = ch1 / (ch1 + ch0) if ch1 + ch0 else 0
    if ratio >= 0.85:
        return 0.0
    a, b = LIGHT_COEFFICIENTS[0 if ratio < 0.45 else 1 if ratio < 0.64 else 2]
    return round(max(0.0, a * ch0 + b * ch1), 2)


def accel_values(data):
    axes = []
    for i in (0, 2, 4):
        raw = (data[i + 1] << 4) | (data[i] >> 4)
        axes.append(raw - 4096 if raw & 0x800 else raw)
    return axes


class Inputs:
    def __init__(self, enabled=('light', 'acceleration', 'climate', 'buttons')):
        self.bus = I2C(0, scl=Pin(48), sda=Pin(47), freq=100000)
        self.config_errors = {}
        for key, configure in (('light', self.configure_light), ('acceleration', self.configure_accel),
                               ('climate', self.configure_climate), ('buttons', self.configure_buttons)):
            if key not in enabled:
                continue
            try:
                configure()
            except OSError as exc:
                self.config_errors[key] = str(exc)

    def configure_light(self):
        self.bus.writeto_mem(LTR303, 0x80, b'\x01')
        self.bus.writeto_mem(LTR303, 0x85, b'\x03')

    def configure_accel(self):
        # Vendor 12-bit, block update, XYZ enabled, same output format as its driver.
        self.bus.writeto_mem(SC7A20, 0x23, b'\x88')
        self.bus.writeto_mem(SC7A20, 0x20, b'\x27')

    def configure_climate(self):
        if not self.bus.readfrom_mem(AHT20, 0x71, 1)[0] & 8:
            self.bus.writeto(AHT20, b'\xbe\x08\x00')
            time.sleep_ms(10)

    def configure_buttons(self):
        flags = self.bus.readfrom_mem(XL9555, 0x06, 2)
        self.bus.writeto_mem(XL9555, 0x06, bytes((flags[0] | 4, flags[1] | 16)))

    def light(self):
        return light_value(self.bus.readfrom_mem(LTR303, 0x88, 4))

    def acceleration(self):
        return accel_values(self.bus.readfrom_mem(SC7A20, 0xA8, 6))

    def buttons(self):
        pins = self.bus.readfrom_mem(XL9555, 0, 2)
        return int(not pins[1] & 16), int(not pins[0] & 4)

    def trigger_climate(self):
        self.bus.writeto(AHT20, b'\xac\x33\x00')

    def climate(self):
        return climate_values(self.bus.readfrom(AHT20, 7))
