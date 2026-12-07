"""Repeated real-board sensor reads and resource measurements; no firmware writes."""
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics
import time

import k10
from console_server import Console

SENSORS = ('temperature_c', 'humidity_percent', 'light', 'acceleration', 'button_a', 'button_b')


def valid_value(name, value):
    def finite(number):
        return isinstance(number, (int, float)) and not isinstance(number, bool) and math.isfinite(number)
    if name == 'acceleration':
        return isinstance(value, list) and len(value) == 3 and all(finite(x) for x in value)
    if name.startswith('button_'):
        return value in (0, 1) and isinstance(value, (int, bool))
    if not finite(value):
        return False
    if name == 'humidity_percent':
        return 0 <= value <= 100
    return True


def summarize(samples):
    summary = {}
    for name in SENSORS:
        values, failures = [], []
        for row in samples:
            item = row.get('sensors', {}).get(name, {})
            if item.get('ok') and valid_value(name, item.get('value')):
                values.append(item['value'])
            else:
                failures.append({'time': row['time'], 'error': item.get('error', 'Missing or invalid reading')})
        entry = {'reads': len(samples), 'valid_reads': len(values), 'errors': failures,
                 'read_pass': bool(values) and not failures,
                 'changes': sum(a != b for a, b in zip(values, values[1:]))}
        if values:
            columns = list(zip(*values)) if name == 'acceleration' else [values]
            entry['range'] = [{'min': min(v), 'max': max(v), 'mean': statistics.mean(v),
                               'stddev': statistics.pstdev(v)} for v in columns]
            if name.startswith('button_'):
                entry['observed_states'] = sorted(set(values))
                entry['both_states_observed'] = len(set(values)) == 2
        summary[name] = entry
    return summary


def run(port, seconds=120, interval=.5):
    console = Console(port)
    folder = console.folder
    samples, telemetry, benchmarks = [], [], []
    report = {'mode': 'REAL HARDWARE / USB RPC', 'port': port, 'started': datetime.now(timezone.utc).isoformat(),
              'notes': ['Valid reads do not establish calibrated accuracy.',
                        'Acceleration and light retain vendor raw units.',
                        'Polling can miss short button presses.',
                        'DMA/internal memory pools overlap and must not be added.',
                        'CPU frequency and task duration are not CPU utilization.']}
    print('Evidence:', folder, flush=True)
    try:
        console.serial = k10.open_port(port)
        console.serial.write(b'\n')
        report['probe'], _, _ = console.rpc('probe')
        report['gc_before'], _, _ = console.rpc('lab_gc')
        for _ in range(3):
            result, _, _ = console.rpc('lab_benchmark')
            benchmarks.append(result)
        started, next_metrics, next_print = time.monotonic(), 0, 0
        with (folder / 'sensor-samples.jsonl').open('w', encoding='utf8', buffering=1) as out:
            while time.monotonic() - started < seconds:
                cycle = time.monotonic()
                sensors, latency, size = console.rpc('sensors')
                row = {'time': time.time(), 'latency_ms': latency, 'rx_bytes': size, 'sensors': sensors}
                samples.append(row)
                out.write(json.dumps(row, ensure_ascii=False) + '\n')
                if cycle >= next_metrics:
                    status, elapsed, _ = console.rpc('lab_status')
                    telemetry.append({'time': time.time(), 'latency_ms': elapsed, **status})
                    next_metrics = cycle + 5
                if cycle >= next_print:
                    print('samples', len(samples), json.dumps(sensors, ensure_ascii=False), flush=True)
                    next_print = cycle + 10
                time.sleep(max(0, interval - (time.monotonic() - cycle)))
        report['gc_after'], _, _ = console.rpc('lab_gc')
        for _ in range(3):
            result, _, _ = console.rpc('lab_benchmark')
            benchmarks.append(result)
        report['duration_s'] = round(time.monotonic() - started, 3)
        report['sensors'] = summarize(samples)
        durations = sorted(row['latency_ms'] for row in samples)
        report['rpc_latency_ms'] = {'median': statistics.median(durations),
                                    'p95': durations[math.ceil(.95 * len(durations)) - 1], 'max': max(durations)}
        report['valid_reads_pass'] = all(x['read_pass'] for x in report['sensors'].values())
        report['telemetry'] = telemetry
        report['benchmarks'] = benchmarks
        report['gc_retained_change_bytes'] = report['gc_after']['after']['gc']['used'] - report['gc_before']['after']['gc']['used']
        report['uptime_monotonic'] = all(a['uptime_ms'] <= b['uptime_ms'] for a, b in zip(telemetry, telemetry[1:]))
        report['audio_muted_all_samples'] = bool(telemetry) and all(x['audio_muted'] for x in telemetry)
        report['completed'] = True
    except Exception as error:
        report.update(completed=False, error=str(error), sensors=summarize(samples), telemetry=telemetry)
        raise
    finally:
        (folder / 'sensor-validation.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
        console.close_port()
        console.logfile.close()
        console.samples.close()
    print('RESULT', json.dumps({k: v for k, v in report.items() if k not in ('probe', 'telemetry', 'benchmarks')}, ensure_ascii=False), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True)
    parser.add_argument('--seconds', type=int, default=120, choices=range(5, 1801))
    parser.add_argument('--interval', type=float, default=.5)
    args = parser.parse_args()
    if not .2 <= args.interval <= 10:
        parser.error('Interval must be between 0.2 and 10 seconds')
    result = run(args.port, args.seconds, args.interval)
    raise SystemExit(0 if result['valid_reads_pass'] else 1)
