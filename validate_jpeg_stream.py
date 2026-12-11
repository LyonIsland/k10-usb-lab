"""Measure K10 native JPEG over a single LAN stream and optionally validate an OTA trial."""

import argparse
import http.client
import io
import json
from pathlib import Path
import statistics
import time

from ota_client import Client, build_package


MJPEG_CONTENT_TYPE = 'multipart/x-mixed-replace; boundary=k10frame'


def jpeg_size(data):
    if data[:2] != b'\xff\xd8' or data[-2:] != b'\xff\xd9':
        raise ValueError('Invalid JPEG boundaries')
    stream = io.BytesIO(data)
    stream.read(2)
    while stream.read(1) == b'\xff':
        marker = stream.read(1)
        length = int.from_bytes(stream.read(2), 'big')
        if length < 2:
            break
        if marker == b'\xc0' and length >= 8:
            stream.read(1)
            height = int.from_bytes(stream.read(2), 'big')
            width = int.from_bytes(stream.read(2), 'big')
            return width, height
        stream.seek(length - 2, 1)
    raise ValueError('JPEG frame has no baseline dimensions')


def measure(client, seconds, sample_jpeg=None):
    connection = http.client.HTTPConnection(client.host, timeout=4)
    before = client.request('GET', '/jpeg/status')
    samples = []
    try:
        started = time.monotonic()
        connection.request('GET', '/stream', headers={'Connection': 'close'})
        response = connection.getresponse()
        if response.status != 200 or response.getheader('Content-Type') != MJPEG_CONTENT_TYPE:
            raise RuntimeError(f'Stream returned HTTP {response.status}')
        deadline = started + seconds
        while time.monotonic() < deadline:
            line = response.readline(128)
            if line != b'--k10frame\r\n':
                raise ValueError('Lost MJPEG boundary')
            headers = http.client.parse_headers(response)
            length = int(headers['Content-Length'])
            if headers['Content-Type'] != 'image/jpeg' or not 4 <= length <= 32768:
                raise ValueError('Invalid MJPEG frame headers')
            frame = response.read(length)
            received = time.monotonic()
            size = jpeg_size(frame)
            if size != (before['width'], before['height']) or response.read(2) != b'\r\n':
                raise ValueError('Unexpected frame dimensions or multipart suffix')
            seq = int(headers['X-K10-Frame'])
            if samples and seq != samples[-1]['sequence'] + 1:
                raise ValueError('Missing or duplicate JPEG frame')
            if not samples and sample_jpeg is not None:
                sample_jpeg.parent.mkdir(parents=True, exist_ok=True)
                sample_jpeg.write_bytes(frame)
            samples.append({'sequence': seq, 'arrived_ms': round((received-started)*1000, 2),
                            'size_b': length, 'capture_us': int(headers['X-K10-Capture-Us']),
                            'encode_us': int(headers['X-K10-Encode-Us'])})
    finally:
        connection.close()
    if len(samples) < 3:
        raise RuntimeError('Expected at least three consecutive JPEG frames')
    after = client.request('GET', '/jpeg/status')
    gaps = [right['arrived_ms'] - left['arrived_ms'] for left, right in zip(samples, samples[1:])]
    return {'before': before, 'after': after, 'frames': len(samples),
            'fps': round(len(gaps) * 1000 / sum(gaps), 2),
            'first_frame_ms': samples[0]['arrived_ms'],
            'gap_p50_ms': round(statistics.median(gaps), 2),
            'gap_p95_ms': round(statistics.quantiles(gaps, n=20, method='inclusive')[18], 2),
            'gap_max_ms': round(max(gaps), 2),
            'capture_median_ms': statistics.median(frame['capture_us'] for frame in samples) / 1000,
            'encode_median_ms': statistics.median(frame['encode_us'] for frame in samples) / 1000,
            'jpeg_median_b': statistics.median(frame['size_b'] for frame in samples),
            'samples': samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--seconds', type=float, default=10)
    parser.add_argument('--deploy', metavar='VERSION')
    parser.add_argument('--source', type=Path, default=Path(__file__).parent / 'apps/jpeg_camera')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--sample-jpeg', type=Path, help='Save the first verified frame')
    parser.add_argument('--trial-only', action='store_true',
                        help='Leave an OTA trial unconfirmed for visual inspection')
    args = parser.parse_args()
    if args.seconds <= 0 or args.deploy and args.seconds > 20:
        parser.error('Trial measurements must be greater than zero and at most 20 seconds')
    if args.trial_only and not args.deploy:
        parser.error('--trial-only requires --deploy')
    client = Client(args.host)
    result = {}
    try:
        if args.deploy:
            result['deployment'] = client.deploy(
                build_package(args.source, args.deploy), trial_only=True)
        result['stream'] = measure(client, args.seconds, args.sample_jpeg)
        if args.deploy:
            if result['stream']['after']['errors'] != 0:
                raise RuntimeError('JPEG capture errors during the trial')
            if not args.trial_only:
                result['confirmed'] = client.confirm_trial(result['deployment']['after'])
        print(json.dumps({k: v for k, v in result['stream'].items() if k != 'samples'}, indent=2))
    except Exception as error:
        result['error'] = str(error)
        raise
    finally:
        result['ota_events'] = client.events
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    main()
