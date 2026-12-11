"""Measure frame delivery without storing or displaying camera images."""

import argparse
import http.client
import json
from statistics import median
from struct import unpack
import time

from apps.sensor_lab.video import PAYLOAD_BYTES


def measure(host, seconds, *, port=80, endpoint='/sensor-lab/video', full_color=False, detail=False):
    stamps, sequences, ages = [], [], []
    formats = set()
    reconnects = byte_count = 0
    started = time.monotonic()
    deadline = started + seconds
    last_error = None
    headers = {'X-K10-Video-Format': 'rgb565' if full_color else 'rgb332'} if full_color or detail else {}
    while time.monotonic() < deadline:
        connection = http.client.HTTPConnection(host, port, timeout=3)
        try:
            connection.request('GET', endpoint, headers=headers)
            response = connection.getresponse()
            content_type = response.getheader('Content-Type')
            if response.status != 200 or content_type not in PAYLOAD_BYTES:
                raise RuntimeError('Continuous camera stream HTTP %d' % response.status)
            formats.add(content_type)
            packet_size = PAYLOAD_BYTES[content_type] + 8
            while time.monotonic() < deadline:
                packet = response.read(packet_size)
                if len(packet) != packet_size:
                    raise RuntimeError('Video stream ended during the measurement')
                sequence, age = unpack('>II', packet[:8])
                stamps.append(time.monotonic())
                sequences.append(sequence)
                ages.append(age)
                byte_count += packet_size
        except (OSError, RuntimeError, http.client.HTTPException) as error:
            reconnects += 1
            last_error = str(error)
            time.sleep(min(.25, max(0, deadline - time.monotonic())))
        finally:
            connection.close()
    if len(stamps) < 2:
        raise RuntimeError('At least two video frames are needed. ' + (last_error or ''))
    gaps = sorted((later - earlier) * 1000 for earlier, later in zip(stamps, stamps[1:]))
    longest = max(gaps[-1], (stamps[0] - started) * 1000, (deadline - stamps[-1]) * 1000)
    return {'frames': len(stamps), 'fps': round(len(stamps) / seconds, 2), 'formats': sorted(formats),
            'transport_mbps': round(byte_count * 8 / seconds / 1_000_000, 3),
            'first_frame_ms': round((stamps[0] - started) * 1000),
            'median_frame_gap_ms': round(median(gaps)), 'p95_frame_gap_ms': round(gaps[int(.95 * (len(gaps) - 1))]),
            'max_gap_including_startup_ms': round(longest), 'gaps_over_250_ms': sum(gap > 250 for gap in gaps),
            'reconnects': reconnects, 'last_error': last_error,
            'max_board_queue_ms': max(ages), 'frames_skipped': sum(max(0, b - a - 1)
                                                                   for a, b in zip(sequences, sequences[1:]))}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('host')
    parser.add_argument('--seconds', type=int, choices=range(2, 121), default=10,
                        metavar='2–120')
    parser.add_argument('--port', type=int, default=80)
    parser.add_argument('--relay', action='store_true', help='Measure the local console proxy')
    parser.add_argument('--full-color', action='store_true', help='Request the unquantized RGB565 stream directly from the board')
    parser.add_argument('--detail', action='store_true', help='Request 160 × 120 RGB332')
    args = parser.parse_args()
    path = '/api/demo/video' if args.relay else '/sensor-lab/video'
    if args.relay and args.full_color:
        parser.error('--full-color needs a direct board connection')
    if args.detail and args.full_color:
        parser.error('--detail and --full-color are mutually exclusive')
    if args.relay and args.detail:
        path += '?quality=detail'
    print(json.dumps(measure(args.host, args.seconds, port=args.port, endpoint=path,
                             full_color=args.full_color, detail=args.detail), indent=2))
