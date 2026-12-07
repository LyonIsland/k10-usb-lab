"""Observe live camera, HTTP, sensors and memory together; never write firmware."""
import argparse
import json
import statistics
import time

import k10
from console_server import Console
from validate_sensors import summarize


def run(port, seconds=180):
    console = Console(port)
    rows = []
    report = {'mode': 'REAL HARDWARE / USB + LAN HTTP', 'completed': False}
    print('Evidence:', console.folder, flush=True)
    try:
        console.serial = k10.open_port(port)
        console.serial.write(b'\n')
        report['gc_before'] = console.rpc('lab_gc')[0]
        start = time.monotonic()
        with (console.folder / 'camera-samples.jsonl').open('w', encoding='utf8', buffering=1) as out:
            while time.monotonic() - start < seconds:
                status, latency, _ = console.rpc('lab_status', timeout=10)
                sensors, sensor_latency, _ = console.rpc('sensors', timeout=10)
                row = {'time': time.time(), 'status': status, 'rpc_ms': latency,
                       'sensors': sensors, 'sensor_rpc_ms': sensor_latency}
                began = time.monotonic()
                try:
                    row['frame'] = k10.frame_check(status['network']['lan'], timeout=5)
                except Exception as error:
                    row['frame'] = {'error': str(error)}
                row['http_ms'] = round((time.monotonic() - began) * 1000, 2)
                rows.append(row)
                out.write(json.dumps(row, ensure_ascii=False) + '\n')
                print('sample', len(rows), 'frame', row['frame'].get('bytes', row['frame'].get('error')),
                      'HTTP ms', row['http_ms'], 'DMA largest', status['memory']['dma']['largest'], flush=True)
                time.sleep(.5)
        report['gc_after'] = console.rpc('lab_gc')[0]
        report['duration_s'] = round(time.monotonic() - start, 2)
        report['completed'] = True
    except Exception as error:
        report['error'] = str(error)
    finally:
        report['samples'] = len(rows)
        report['sensors'] = summarize(rows)
        report['http_successes'] = sum(r['frame'].get('bytes') == 38400 for r in rows)
        report['fresh_samples'] = sum(bool(r['status']['camera']['fresh']) for r in rows)
        report['silent_samples'] = sum(bool(r['status']['audio_muted']) for r in rows)
        report['camera_first_samples'] = sum(r['status']['boot'] == 'camera_first' for r in rows)
        report['uptime_monotonic'] = bool(rows) and all(
            a['status']['uptime_ms'] < b['status']['uptime_ms'] for a, b in zip(rows, rows[1:]))
        if len(rows) > 1:
            first, last = rows[0]['status'], rows[-1]['status']
            if all(isinstance(s['camera'].get('frames'), int) for s in (first, last)):
                elapsed = last['uptime_ms'] - first['uptime_ms']
                if elapsed > 0 and report['uptime_monotonic']:
                    report['capture_fps'] = round(1000 * (last['camera']['frames'] - first['camera']['frames']) / elapsed, 3)
        if rows:
            report['dma_largest_min'] = min(r['status']['memory']['dma']['largest'] for r in rows)
            report['gc_free_min'] = min(r['status']['memory']['gc']['free'] for r in rows)
            for field in ('rpc_ms', 'sensor_rpc_ms', 'http_ms'):
                values = sorted(r[field] for r in rows)
                report[field] = {'median': statistics.median(values), 'max': max(values)}
        report['passed'] = bool(rows) and report['completed'] and report['uptime_monotonic'] and all(
            report[k] == len(rows) for k in ('http_successes', 'fresh_samples', 'silent_samples', 'camera_first_samples')) and all(
            v['read_pass'] for v in report['sensors'].values())
        report['screen_errors'] = [r['status']['camera']['screen_error'] for r in rows if r['status']['camera'].get('screen_error')]
        report['passed'] = report['passed'] and not report['screen_errors']
        if 'gc_after' in report:
            report['gc_retained_change_bytes'] = report['gc_after']['after']['gc']['used'] - report['gc_before']['after']['gc']['used']
        (console.folder / 'camera-validation.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
        console.close_port()
        console.logfile.close()
        console.samples.close()
    print(json.dumps({k: v for k, v in report.items() if k not in ('sensors', 'gc_before', 'gc_after')}, ensure_ascii=False), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True)
    parser.add_argument('--seconds', type=int, choices=range(10, 1801), default=180)
    args = parser.parse_args()
    raise SystemExit(0 if run(args.port, args.seconds)['passed'] else 1)
