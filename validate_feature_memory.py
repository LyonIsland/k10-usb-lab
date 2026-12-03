"""Compare screen refresh and LAN frame load without changing board firmware."""
import argparse
from datetime import datetime, timezone
import ipaddress
import json
import statistics
import threading
import time
import urllib.request

import k10
from console_server import Console


MODES = {
    'idle': (False, 2000, False),
    'screen_2s': (True, 2000, False),
    'screen_1s': (True, 1000, False),
    'http': (True, 2000, True),
}


def measure(console, mode, seconds, address):
    enabled, interval, use_http = MODES[mode]
    console.rpc('lab_display', params={'enabled': enabled, 'interval_ms': interval})
    time.sleep(2)
    console.rpc('lab_gc')
    samples, transfers = [], []
    stop = threading.Event()

    def request_frames():
        while not stop.is_set():
            start = time.monotonic()
            try:
                k10.frame_check(address, timeout=4)
                transfers.append({'ok': True, 'ms': round(1000 * (time.monotonic() - start), 2)})
            except Exception as error:
                transfers.append({'ok': False, 'error': str(error)})
            stop.wait(.1)

    worker = threading.Thread(target=request_frames, daemon=True)
    if use_http:
        worker.start()
    try:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            started = time.monotonic()
            status, latency, _ = console.rpc('lab_status', timeout=8)
            if status['boot'] != 'camera_first' or not status['camera']['ready'] or not status['audio_muted']:
                raise RuntimeError('Expected a muted, camera-first boot with active camera')
            if samples and status['uptime_ms'] <= samples[-1]['status']['uptime_ms']:
                raise RuntimeError('Board restarted during measurement')
            if status['camera'].get('screen_error'):
                raise RuntimeError(status['camera']['screen_error'])
            samples.append({'status': status, 'rpc_ms': latency})
            stop.wait(max(0, .4 - (time.monotonic() - started)))
    finally:
        stop.set()
        if use_http:
            worker.join(12)
    if len(samples) < 2 or (use_http and not any(item['ok'] for item in transfers)):
        raise RuntimeError('Insufficient live samples or HTTP frames')
    return {'mode': mode, 'samples': samples, 'http': transfers}


def summarize(row):
    samples = row['samples']
    statuses = [sample['status'] for sample in samples]
    first, last = statuses[0], statuses[-1]
    usage = {}
    for key in ('internal', 'psram'):
        values = [item['memory'][key]['total'] - item['memory'][key]['free'] for item in statuses]
        usage[key] = {'median': statistics.median(values), 'peak': max(values)}
    http = [item['ms'] for item in row['http'] if item['ok']]
    return {
        'mode': row['mode'], 'samples': len(samples), 'usage': usage,
        'fps': round(1000 * (last['camera']['frames'] - first['camera']['frames']) /
                     (last['uptime_ms'] - first['uptime_ms']), 2),
        'rpc_ms': statistics.median(sample['rpc_ms'] for sample in samples),
        'max_tick_ms': max(status['loop']['last_us'] for status in statuses) / 1000,
        'dma_min': min(status['memory']['dma']['largest'] for status in statuses),
        'http_ok': len(http), 'http_errors': len(row['http']) - len(http),
        'http_ms': statistics.median(http) if http else None,
    }


def compare(baseline, active):
    return {key: {metric: active['usage'][key][metric] - baseline['usage'][key][metric]
                  for metric in ('median', 'peak')} for key in ('internal', 'psram')}


def run(port, seconds, console_url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def read_state():
        with opener.open(console_url + '/api/state', timeout=5) as reply:
            return json.load(reply)

    def action(name):
        request = urllib.request.Request(console_url + '/api/action', json.dumps({'action': name}).encode(),
                                         {'Origin': console_url, 'Content-Type': 'application/json',
                                          'X-K10-Token': read_state()['token']})
        with opener.open(request, timeout=5):
            pass

    paused = read_state()['paused']
    console = None
    try:
        if not paused:
            action('pause')
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            state = read_state()
            if state['paused'] and not state['busy']:
                break
            time.sleep(.25)
        else:
            raise TimeoutError('Console did not release USB')
        console = Console(port)
        console.serial = k10.open_port(port)
        console.serial.write(b'\n')
        initial = console.rpc('lab_status', timeout=8)[0]
        address = ipaddress.IPv4Address(initial['network']['lan'])
        if not address.is_private or address.is_unspecified:
            raise ValueError('Expected a private board IPv4 address')
        previous = {'enabled': initial['camera']['display_enabled'],
                    'interval_ms': initial['camera']['display_interval_ms']}
        print('Evidence:', console.folder, flush=True)
        raw, rounds = [], []
        try:
            for order in (tuple(MODES), tuple(reversed(MODES))):
                round_data = {}
                for mode in order:
                    trial = measure(console, mode, seconds, str(address))
                    if raw and trial['samples'][0]['status']['uptime_ms'] <= raw[-1]['samples'][-1]['status']['uptime_ms']:
                        raise RuntimeError('Board restarted between measurements')
                    raw.append(trial)
                    (console.folder / 'feature-memory-samples.json').write_text(json.dumps(raw, indent=2), encoding='utf8')
                    round_data[mode] = summarize(trial)
                    print(json.dumps(round_data[mode]), flush=True)
                rounds.append(round_data)
        finally:
            console.rpc('lab_display', params=previous, timeout=8)
        report = {'date': datetime.now(timezone.utc).isoformat(), 'phase_seconds': seconds,
                  'rounds': rounds, 'evidence': console.folder.name,
                  'screen': [compare(group['idle'], group['screen_2s']) for group in rounds],
                  'http': [compare(group['screen_2s'], group['http']) for group in rounds]}
        path = k10.LOCAL / 'feature-memory-latest.json'
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps(report, indent=2), encoding='utf8')
        temp.replace(path)
    finally:
        if console is not None:
            console.close_port()
            console.logfile.close()
            console.samples.close()
        if not paused:
            action('resume')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default='COM6')
    parser.add_argument('--seconds', type=int, choices=range(12, 121), default=18)
    parser.add_argument('--console', default='http://127.0.0.1:8766')
    args = parser.parse_args()
    run(args.port, args.seconds, args.console)
