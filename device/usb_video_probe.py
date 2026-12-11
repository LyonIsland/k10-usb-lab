"""In-memory K10 benchmark payload. Host provides CONFIG via the raw REPL."""

import machine
import micropython
import sys
import time
from struct import pack

FRAME_HEADER = '<4s6I'


class SingleFrameDriver:
    def __init__(self, driver, frame_size, clock):
        self.driver = driver
        self.frame_size = frame_size
        self.clock = clock

    def init(self, device):
        driver = self.driver
        options = {'framesize': getattr(driver, self.frame_size), 'fb_size': 1}
        if self.clock == 20:
            options['xclk_freq'] = driver.XCLK_20MHz
        if driver.init(device, **options) is False:
            raise OSError('K10 camera initialization failed')

    def __getattr__(self, name):
        return getattr(self.driver, name)


@micropython.viper
def rgb332(source, target, count: int):
    # Each aligned word holds two big-endian RGB565 pixels. Convert both
    # 16-bit lanes in parallel, then store their low bytes together.
    src = ptr32(source)
    dst = ptr16(target)
    for i in range(count >> 1):
        pair = src[i]
        colors = (pair & 0x00e000e0) | ((pair & 0x00070007) << 2) | ((pair >> 11) & 0x00030003)
        dst[i] = (colors & 255) | ((colors >> 8) & 65280)


def write_all(stream, data):
    size = len(data)
    sent = stream.write(data)
    if sent == size:
        return
    view = memoryview(data)
    if not sent:
        raise OSError('USB write stopped')
    while sent < size:
        count = stream.write(view[sent:])
        if not count:
            raise OSError('USB write stopped')
        sent += count


def bench(config):
    format_name, sensor_mode, width, height, quality, duration, cpu_mhz, camera_mhz = config
    original_cpu = machine.freq()
    watchdog = globals().get('_startup_watchdog')
    if watchdog is None:
        watchdog = machine.WDT(timeout=30000)
    camera = None
    writer = sys.stdout.buffer
    try:
        if cpu_mhz:
            machine.freq(cpu_mhz * 1000000)
        if format_name == 'link':
            raw = bytes(range(256)) * 256
        else:
            if format_name == 'jpeg':
                import k10jpeg
                encoded = memoryview(bytearray(32768))
                scratch = bytearray(width * 16 * 3)
            elif format_name == 'rgb332':
                check = bytearray(4)
                rgb332(b'\xf8\x00\x07\xe0\x00\x1f\xff\xff', check, 4)
                if check != b'\xe0\x1c\x03\xff':
                    raise ValueError('RGB332 packing check failed')
                compact = bytearray(width * height)
            from k10_base import Camera
            camera = Camera()
            camera.cam = SingleFrameDriver(camera.cam, sensor_mode, camera_mhz)
            camera.init()
            for _ in range(4):
                watchdog.feed()
                camera.cam.capture()

        write_all(writer, b'K10USB1>')
        write_all(writer, pack('<I', machine.freq()))
        started = time.ticks_ms()
        # A live host renews its lease so cable loss can release the camera.
        last_host = started
        if not duration:
            import uselect
            control = uselect.poll()
            control.register(sys.stdin, uselect.POLLIN)
        series = last_start = last_write = 0
        while not duration or time.ticks_diff(time.ticks_ms(), started) < duration:
            watchdog.feed()
            if not duration:
                if control.poll(0):
                    signal = sys.stdin.read(1)
                    if signal == 'S':
                        break
                    if signal == 'H':
                        last_host = time.ticks_ms()
                if time.ticks_diff(time.ticks_ms(), last_host) > 5000:
                    break
            now = time.ticks_us()
            gap = time.ticks_diff(now, last_start) if series else 0
            last_start = now
            capture_us = encode_us = 0
            if camera is not None:
                raw = camera.cam.capture()
                capture_us = time.ticks_diff(time.ticks_us(), now)
                if not raw or len(raw) != width * height * 2:
                    raise OSError('Invalid RGB565 frame')
            payload = raw
            if format_name == 'jpeg':
                stamp = time.ticks_us()
                length = k10jpeg.encode_into(raw, encoded, scratch, width, height, quality)
                encode_us = time.ticks_diff(time.ticks_us(), stamp)
                if not length:
                    raise OSError('JPEG encoder output is full')
                payload = encoded[:length]
            elif format_name == 'rgb332':
                stamp = time.ticks_us()
                rgb332(raw, compact, width * height)
                encode_us = time.ticks_diff(time.ticks_us(), stamp)
                payload = compact
            elif format_name == 'capture':
                payload = b''
            send_at = time.ticks_us()
            write_all(writer, pack(FRAME_HEADER, b'K10F', series, len(payload), capture_us,
                                   encode_us, last_write, gap))
            if payload:
                write_all(writer, payload)
            last_write = time.ticks_diff(time.ticks_us(), send_at)
            series += 1
        write_all(writer, pack(FRAME_HEADER, b'K10E', series, 0, 0, 0, last_write,
                               time.ticks_diff(time.ticks_ms(), started)))
    finally:
        if camera is not None:
            camera.cam.deinit()
        if machine.freq() != original_cpu:
            machine.freq(original_cpu)
        watchdog.feed()


bench(CONFIG)
