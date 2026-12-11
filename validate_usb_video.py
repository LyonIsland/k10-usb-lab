"""Measure K10 camera and the native USB serial link without Wi-Fi or flash writes."""

import argparse
import hashlib
import json
from pathlib import Path
import statistics
from struct import Struct
import time

from mpremote.transport import TransportError
from mpremote.transport_serial import SerialTransport
from serial.tools.list_ports import comports

from validate_jpeg_stream import jpeg_size

SOURCE = Path(__file__).resolve().parent / 'device/usb_video_probe.py'
HEADER = Struct('<4s6I')
PREAMBLE = b'K10USB1>'
PATTERN = bytes(range(256)) * 256
SIZES = {
    '96': ('FRAME_96X96', 96, 96),
    '160': ('FRAME_QQVGA', 160, 120),
    'hq': ('FRAME_HQVGA', 240, 176),
    '240': ('FRAME_QVGA', 240, 320),
}
PROFILES = {
    'link': ('link', '', 0, 0),
    **{f'{name}-{kind}': (kind, *size) for name, size in SIZES.items()
       for kind in ('capture', 'raw', 'rgb332', 'jpeg')},
}


def wait_marker(port):
    deadline = time.monotonic() + 12
    data = bytearray()
    while time.monotonic() < deadline:
        data.extend(port.read(1))
        if data.endswith(PREAMBLE):
            return
        if len(data) > 2048:
            del data[:-1024]
    raise RuntimeError('Board did not start USB framing: ' + repr(bytes(data[-500:])))


def read_exact(port, size):
    result = bytearray(size)
    offset = 0
    deadline = time.monotonic() + 10
    with memoryview(result) as buffer:
        while offset < size:
            received = port.readinto(buffer[offset:])
            if received:
                offset += received
            if time.monotonic() >= deadline and offset < size:
                raise TimeoutError(f'Incomplete USB block ({offset}/{size} bytes)')
    return result


def read_benchmark(port, kind, width, height):
    wait_marker(port)
    frequency_hz = int.from_bytes(read_exact(port, 4), 'little')
    expected_size = {'link': len(PATTERN), 'capture': 0, 'raw': width * height * 2,
                     'rgb332': width * height}
    baseline = time.monotonic()
    samples = []
    last_frame = None
    while True:
        header = read_exact(port, HEADER.size)
        magic, seq, length, capture_us, encode_us, tx_us, interval = HEADER.unpack(header)
        if seq != len(samples):
            raise RuntimeError(f'Unexpected USB frame sequence {seq}, expected {len(samples)}')
        if magic == b'K10E' and length == 0:
            if samples:
                samples[-1]['write_us'] = tx_us
            return frequency_hz, interval, samples, last_frame
        if magic != b'K10F':
            raise RuntimeError(f'Invalid USB header {header[:12].hex()}')
        if kind == 'jpeg':
            if not 4 <= length <= 32768:
                raise ValueError(f'Invalid JPEG size {length}')
        elif length != expected_size[kind]:
            raise ValueError(f'Unexpected {kind} payload size {length}')
        payload = read_exact(port, length)
        arrived = time.monotonic() - baseline
        if kind == 'link' and payload != PATTERN:
            raise ValueError('USB binary pattern was modified')
        if kind == 'jpeg' and jpeg_size(payload) != (width, height):
            raise ValueError('JPEG frame geometry mismatch')
        if samples:
            samples[-1]['write_us'] = tx_us
        samples.append({'sequence': seq, 'arrived_s': arrived, 'bytes': length,
                        'capture_us': capture_us, 'encode_us': encode_us, 'interval_us': interval})
        last_frame = payload


def summarize(samples):
    if len(samples) < 3:
        raise RuntimeError('Too few frames to measure')
    elapsed = samples[-1]['arrived_s'] - samples[0]['arrived_s']
    gaps = [(b['arrived_s'] - a['arrived_s']) * 1000 for a, b in zip(samples, samples[1:])]
    return {'frames': len(samples), 'fps': round((len(samples) - 1) / elapsed, 2),
            'gap_p95_ms': round(statistics.quantiles(gaps, n=20, method='inclusive')[18], 2),
            'gap_max_ms': round(max(gaps), 2),
            'payload_mbps': round(sum(item['bytes'] for item in samples[1:]) * 8e-6 / elapsed, 3),
            **{f'{field}_median_ms': round(statistics.median(row[field] for row in samples) / 1000, 3)
               for field in ('capture_us', 'encode_us', 'write_us')}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True)
    parser.add_argument('--profile', choices=PROFILES, action='append', required=True)
    parser.add_argument('--seconds', type=float, default=12)
    parser.add_argument('--cpu-mhz', type=int, choices=(160, 240), default=0)
    parser.add_argument('--xclk-mhz', type=int, choices=(20,), default=0)
    parser.add_argument('--quality', type=int, choices=range(1, 101), default=70, metavar='1–100')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--restore', choices=('development', 'development-resume', 'run', 'menu'),
                        default='menu')
    args = parser.parse_args()
    if not 2 <= args.seconds <= 120:
        parser.error('--seconds must be between 2 and 120')
    matches = [port for port in comports() if port.device == args.port]
    if not matches or (matches[0].vid, matches[0].pid) != (0x303a, 0x1001):
        parser.error('Select the connected K10 native USB Serial/JTAG port')
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    source = SOURCE.read_text(encoding='utf-8')
    results = {}
    link = SerialTransport(args.port, baudrate=115200, timeout=2)
    command_running = False
    try:
        link.enter_raw_repl(soft_reset=False, timeout_overall=5)
        for profile in args.profile:
            kind, mode, width, height = PROFILES[profile]
            config = (kind, mode, width, height, args.quality, int(args.seconds * 1000),
                      args.cpu_mhz, args.xclk_mhz)
            link.exec_raw_no_follow('CONFIG = %r\n' % (config,) + source)
            command_running = True
            cpu, board_ms, samples, last_frame = read_benchmark(link.serial, kind, width, height)
            _, errors = link.follow(3)
            command_running = False
            if errors:
                raise RuntimeError(errors.decode(errors='replace'))
            summary = summarize(samples)
            record = {'profile': profile, 'width': width, 'height': height, 'cpu_hz': cpu,
                      'xclk_mhz_option': args.xclk_mhz or None, 'board_elapsed_ms': board_ms,
                      'quality': args.quality if kind == 'jpeg' else None, **summary}
            if last_frame and kind != 'link':
                suffix = {'raw': 'rgb565', 'rgb332': 'rgb332', 'jpeg': 'jpg'}[kind]
                (args.output / f'{profile}.{suffix}').write_bytes(last_frame)
                record['last_frame_sha256'] = hashlib.sha256(last_frame).hexdigest()
            results[profile] = {**record, 'samples': samples}
            (args.output / 'result.json').write_text(json.dumps(results, indent=2) + '\n')
            print(json.dumps(record, ensure_ascii=False), flush=True)
    finally:
        try:
            if link.in_raw_repl:
                token = b'' if args.restore == 'menu' else ('K10:' + args.restore).encode()
                if command_running:
                    link.enter_raw_repl(soft_reset=False, timeout_overall=4)
                link.exec_raw_no_follow(f'import machine; machine.RTC().memory({token!r}); machine.reset()')
        finally:
            link.close()


if __name__ == '__main__':
    try:
        main()
    except (OSError, TransportError, ValueError) as error:
        raise SystemExit(f'USB 视频基准中断：{error}') from error
