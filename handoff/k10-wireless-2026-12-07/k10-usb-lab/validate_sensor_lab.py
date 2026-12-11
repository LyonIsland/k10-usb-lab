"""Build, deploy, and archive K10 A Dev hardware combinations via Wi-Fi only."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import http.client
import json
import math
import secrets
from pathlib import Path
import shutil
from threading import Event, Thread
import time

from apps.sensor_lab.profiles import DEFAULT_INPUTS, INPUT_GROUPS, PROFILES
from apps.sensor_lab.audio import RATE, SAMPLES_PER_BLOCK
from input_audio_receiver import AudioReceiver
from ota_client import Client, ROOT, build_package


ALL_PROFILES = ('climate', 'light', 'accelerometer', 'buttons', 'controls', 'microphone',
                'camera_stress', 'audio_camera', 'audio_camera_inputs', 'camera', 'video')
FRAME_BYTES = 160 * 120 * 2
DURATIONS = {name: 12 for name in INPUT_GROUPS}
DURATIONS.update(controls=22, microphone=25, camera_stress=30, camera=30, audio_camera=40, audio_camera_inputs=40)


def now():
    return datetime.now().astimezone().isoformat(timespec='milliseconds')


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    temporary.replace(path)


def http_get(host, path, timeout=10):
    started = time.monotonic()
    connection = http.client.HTTPConnection(host, 80, timeout=timeout)
    try:
        connection.request('GET', path, headers={'Cache-Control': 'no-cache'})
        response = connection.getresponse()
        data = response.read(FRAME_BYTES + 2048)
        return response.status, response.getheader('Content-Type', ''), data, round((time.monotonic() - started) * 1000)
    finally:
        connection.close()


def get_state(host):
    code, _, data, latency = http_get(host, '/sensor-lab/state')
    if code != 200:
        raise RuntimeError('Sensor state HTTP %s' % code)
    return json.loads(data), latency


def get_frame(host):
    try:
        code, content_type, body, elapsed = http_get(host, '/frame')
        valid = code == 200 and content_type == 'application/octet-stream' and len(body) == FRAME_BYTES
        return {'http': code, 'bytes': len(body), 'ms': elapsed, 'valid': valid,
                'sha256': sha256(body).hexdigest() if valid else None}
    except (OSError, http.client.HTTPException) as exc:
        return {'valid': False, 'error': str(exc)}


def wait_status(client, version, timeout=50):
    stop = time.monotonic() + timeout
    while time.monotonic() < stop:
        try:
            current = client.status()
            if current['running_version'] == version and current['healthy']:
                return current
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(1)
    raise TimeoutError('No healthy board status for ' + version)


def deploy(client, package):
    version = package['manifest']['version']
    for attempt in range(3):
        try:
            client.deploy(package)
            return wait_status(client, version)
        except (OSError, http.client.HTTPException) as error:
            print('Wi-Fi retry:', str(error)[:150], flush=True)
            if attempt == 2:
                raise
            try:
                current = client.status()
                if current['active_version'] == version or current['running_version'] == version:
                    current = wait_status(client, version)
                    if current['pending']:
                        client.post('confirm', {'version': version})
                    return wait_status(client, version)
            except (OSError, http.client.HTTPException):
                continue
    raise RuntimeError('Unreachable upload state')


def make_package(profile, folder, stamp, media_trace='', i2s_after_wifi=False):
    source = ROOT / 'apps/sensor_lab'
    package_folder = folder / 'source'
    package_folder.mkdir()
    for path in source.glob('*.py'):
        shutil.copyfile(path, package_folder / path.name)
    token = secrets.token_hex(16) if PROFILES[profile][1] else ''
    settings = ('PROFILE = %r\nAUDIO_TOKEN = %r\nMEDIA_TRACE = %r\nI2S_AFTER_WIFI = %r\n'
                % (profile, token, media_trace, i2s_after_wifi))
    (package_folder / 'settings.py').write_text(settings, encoding='utf8')
    if token:
        write_json(folder / 'receiver.json', {'audio_token': token})
    version_profile = 'av-inputs' if profile == 'audio_camera_inputs' else profile.replace('_', '-')
    package = build_package(package_folder, 'sensor-%s-%s' % (version_profile, stamp))
    write_json(folder / 'package.json', package)
    return package


@contextmanager
def collect_audio(host, token, cursor=0):
    if not token:
        yield None
        return
    stop = Event()
    receiver = AudioReceiver(host, token)
    receiver.cursor = cursor
    worker = Thread(target=receiver.run, args=(stop,), daemon=True)
    worker.start()
    try:
        yield receiver
    finally:
        stop.set()
        worker.join(5)


def sample(host, profile, folder, seconds, frames=True, initial=None, audio_token='', frame_limit=12):
    rows, images, bursts = [], [], []
    if audio_token and initial is None:
        initial, _ = get_state(host)
    cursor = (initial.get('audio_capture') or {}).get('blocks', 0) if initial else 0
    started = time.monotonic()
    deadline = started + seconds
    camera, microphone, *_ = PROFILES[profile]
    with (folder / 'samples.jsonl').open('w', encoding='utf8', buffering=1) as output, collect_audio(host, audio_token, cursor) as audio:
        while time.monotonic() < deadline:
            row = {'time': now()}
            try:
                current, latency = get_state(host)
                current_profile = current.get('status', {}).get('profile')
                if current_profile != profile:
                    raise RuntimeError('Sensor profile changed to %s' % current_profile)
                row['state'], row['latency_ms'] = current, latency
            except (OSError, RuntimeError, ValueError, http.client.HTTPException) as exc:
                row['error'] = str(exc)
            state = row.get('state', {}).get('status', {})
            if camera and frames and not state.get('paused') and (frame_limit is None or len(images) < frame_limit):
                request_count = 2 if profile == 'camera_stress' and len(bursts) < 4 else 1
                if request_count == 2:
                    with ThreadPoolExecutor(max_workers=request_count) as pool:
                        batch = list(pool.map(get_frame, [host] * request_count))
                    bursts.append(batch)
                else:
                    batch = [get_frame(host)]
                images.extend(batch)
                row['frame_requests'] = batch
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False), file=output)
            time.sleep(.72 if profile == 'camera_stress' else 1.1)
    good = [r['state'] for r in rows if 'state' in r]
    last = good[-1] if good else {}
    first = good[0] if good else {}
    initial = initial or first
    start, end = initial.get('status', {}), last.get('status', {})
    board_seconds = max(0, last.get('uptime_ms', 0) - initial.get('uptime_ms', 0)) / 1000
    host_seconds = max(time.monotonic() - started, .001)
    names = INPUT_GROUPS.get(profile, DEFAULT_INPUTS) + (('mic',) if microphone else ())
    counts = {name: end.get('counts', {}).get(name, 0) for name in names}
    ranges = {}
    for name in names:
        values = [s['values'][name] for s in good if name in s['values']]
        if values:
            columns = zip(*values) if isinstance(values[0], list) else [values]
            ranges[name] = [[min(col), max(col)] for col in columns]
    limits = {'climate': ((-40, 85), (0, 100)), 'acceleration': ((-2048, 2047),) * 3,
              'buttons': ((0, 1),) * 2, 'light': ((0, math.inf),), 'mic': ((0, 32768),) * 2}
    ranges_valid = all(len(ranges.get(name, ())) == len(limits[name]) and
                       all(math.isfinite(low) and math.isfinite(high) and minimum <= low <= high <= maximum
                           for (low, high), (minimum, maximum) in zip(ranges[name], limits[name]))
                       for name in names)
    advances = {name: count - start.get('counts', {}).get(name, 0) for name, count in counts.items()}
    error_delta = {key: max(0, value[0] - initial.get('errors', {}).get(key, [0])[0])
                   for key, value in last.get('errors', {}).items()}
    report = {'polls_ok': len(good), 'polls_total': len(rows),
              'http_errors': sorted({row['error'] for row in rows if 'error' in row}),
              'counters': counts, 'advances': advances,
              'ranges': ranges, 'error_delta': error_delta,
              'mode_history': last.get('output_modes', []), 'events': last.get('events', []),
              'pool_dma_min_b': min((d['dma_b'][-1] for d in good if d.get('dma_b')), default=None),
              'pool_python_min_b': min((d['python_free_b'] for d in good), default=None),
              'mic_max': last.get('mic_max'), 'frames_advanced': end.get('frames', 0) - start.get('frames', 0),
              'host_frames_ok': sum(x['valid'] for x in images), 'host_frame_requests': len(images),
              'unique_frame_digests': len({x['sha256'] for x in images if x.get('valid')}),
              'simultaneous_frame_rounds': bursts, 'last_state': last}
    report['checks'] = {'continued_polling': len(good) >= 3 and len(good) == len(rows),
                        'all_inputs_advanced': all(n >= 2 for n in advances.values()),
                        'values_in_hardware_ranges': ranges_valid,
                        'no_new_sensor_errors': bool(good) and not last.get('initialization_errors') and not any(error_delta.values()),
                        'screen_update_reported': bool(end.get('lcd')),
                        'rgb_output_reported': bool(good) and (last.get('rgb_enabled') is False or last.get('rgb') is not None)}
    report['host_observed_seconds'] = round(host_seconds, 3)
    report['board_observed_seconds'] = round(board_seconds, 3)
    report['timing_us'] = last.get('timing_us') or {}
    if camera:
        report['board_capture_fps'] = round(report['frames_advanced'] / board_seconds, 3) if board_seconds else None
        report['host_received_fps'] = round(report['host_frames_ok'] / host_seconds, 3)
    if microphone:
        report['checks']['mic_reads_nonzero'] = any(last.get('mic_max') or [])
        report['audio_startup_error'] = last.get('audio_error')
    if audio is not None:
        stats = audio.status()
        report['audio'] = stats
        captured = max(0, (last.get('audio_capture') or {}).get('blocks', 0) - cursor)
        board_pcm_seconds = captured * SAMPLES_PER_BLOCK / RATE
        report['board_audio_window'] = {'blocks': captured, 'pcm_seconds': round(board_pcm_seconds, 3),
                                        'elapsed_seconds': round(board_seconds, 3)}
        report['checks']['stereo_pcm_on_host'] = stats['blocks'] >= 10 and all(stats['peak'])
        report['checks']['audio_continuity'] = (
            report['checks']['stereo_pcm_on_host'] and not stats['missing_blocks'] and not stats['detected_resets']
            and stats['observed_span_s'] > 0
            and stats['nominal_pcm_seconds'] >= .90 * stats['observed_span_s']
            and stats['max_capture_gap_ms'] <= 240)
        report['checks']['board_audio_continuity'] = bool(board_seconds and board_pcm_seconds >= .95 * board_seconds)
        report['checks']['interactive_audio_delivery'] = (report['checks']['audio_continuity'] and
                                                          stats['max_network_gap_ms'] <= 300)
    if camera and frames:
        report['checks']['fresh_frame_path'] = (report['frames_advanced'] > 0 and
                                               report['host_frames_ok'] >= 3 and
                                               report['host_frames_ok'] == len(images))
    if profile == 'camera_stress' and frames:
        report['checks']['two_viewers'] = len(bursts) >= 3 and all(all(r['valid'] for r in b) for b in bursts)
    return report


def check_reboot(client, old):
    client.post('restart')
    new = client.wait_application(old['running_version'], old['boot_id'])
    return {'before': old['boot_id'], 'after': new['boot_id'],
            'passed': new['boot_id'] != old['boot_id'] and not new['pending']
                      and new['core_sha256'] == old['core_sha256']}


def check_rollback(client, target, folder, stamp):
    source = folder / 'intentional_failure'
    source.mkdir()
    (source / 'app.py').write_text(
        "def start(board):\n    raise RuntimeError('sensor-lab intentional OTA rollback check')\n",
        encoding='utf8')
    package = build_package(source, 'sensor-rollback-' + stamp)
    write_json(folder / 'rollback-package.json', package)
    try:
        deploy(client, package)
    except (RuntimeError, OSError) as exc:
        recovered = wait_status(client, target['running_version'])
        return {'passed': ('intentional OTA rollback' in (recovered['last_error'] or '')
                           and recovered['boot_id'] != target['boot_id'] and not recovered['pending']),
                'reason': str(exc), 'recovered': recovered['running_version'],
                'firmware_integrity': recovered['core_sha256'] == target['core_sha256']}
    return {'passed': False, 'reason': 'The intentional failure unexpectedly started'}


def audio_gate(sampled, with_camera):
    required = ['continued_polling', 'all_inputs_advanced', 'values_in_hardware_ranges', 'no_new_sensor_errors',
                'audio_continuity', 'board_audio_continuity', 'stereo_pcm_on_host']
    if with_camera:
        required.append('fresh_frame_path')
    return all(sampled['checks'].get(name) for name in required)


def missing_media_prerequisite(profile, qualified):
    if PROFILES[profile][0] and 'microphone' not in qualified:
        return 'The microphone-only qualification must pass first'
    if profile == 'audio_camera_inputs' and 'audio_camera' not in qualified:
        return 'The camera and microphone qualification must pass before adding inputs'


def qualify_audio(client, host, profile, folder, package, seconds, entry):
    camera = PROFILES[profile][0]
    target = package['manifest']['version']
    trial = client.deploy(package, trial_only=True)['after']
    entry['trial'] = trial
    token = json.loads((folder / 'receiver.json').read_text())['audio_token']
    screening = folder / 'trial-window'
    screening.mkdir()
    try:
        # OTA status/confirmation hashes resident files. Measure input after
        # that traffic and the initial transfer queue have drained.
        time.sleep(3)
        initial = sample(host, profile, screening, 20, audio_token=token, frame_limit=None)
        entry['short_trial'] = initial
        write_json(screening / 'result.json', initial)
        if not audio_gate(initial, camera):
            entry['qualification_passed'] = False
            return initial
        client.confirm_trial(trial)
        time.sleep(3)
        result = sample(host, profile, folder, seconds, audio_token=token, frame_limit=None)
        entry['qualification_passed'] = audio_gate(result, camera)
        return result
    finally:
        if not entry.get('qualification_passed'):
            try:
                current = client.status()
                if current.get('active_version') == target:
                    entry['restored_version'] = client.rollback()['after']['active_version']
            except (OSError, RuntimeError, ValueError, http.client.HTTPException) as exc:
                entry['restore_error'] = str(exc)


def run(host, profiles, collect_seconds=None, resilience=False, qualify_seconds=None):
    stamp = datetime.now().astimezone().strftime('%Y%m%dT%H%M%S%f')
    version_stamp = stamp[:15] + '-' + stamp[-3:]
    folder = ROOT / '.local/sensor-lab' / stamp
    folder.mkdir(mode=0o700, parents=True)
    print('Evidence:', folder, flush=True)
    report = {'time': now(), 'transport': 'Wi-Fi HTTP OTA; USB not opened',
              'host': host, 'profiles': {}, 'completed': False}
    c = Client(host)
    qualified_media = set()
    try:
        initial_status = c.status()
        report['initial_version'] = initial_status['running_version']
        if collect_seconds:
            begin, _ = get_state(host)
            profile = begin['status']['profile']
            if profile not in profiles:
                raise RuntimeError('Current profile is %s, expected %s' % (profile, ', '.join(profiles)))
            report['profiles'][profile] = sample(host, profile, folder, collect_seconds, frames=False, initial=begin)
        else:
            for profile in profiles:
                print('Starting', profile, flush=True)
                log = folder / profile
                log.mkdir()
                entry = report['profiles'][profile] = {}
                try:
                    if qualify_seconds is not None and PROFILES[profile][1]:
                        missing = missing_media_prerequisite(profile, qualified_media)
                        if missing:
                            entry['skipped'] = missing
                            continue
                        package = make_package(profile, log, version_stamp)
                        entry.update(qualify_audio(c, host, profile, log, package, qualify_seconds, entry))
                        if entry['qualification_passed']:
                            qualified_media.add(profile)
                        continue
                    package = make_package(profile, log, version_stamp)
                    board = deploy(c, package)
                    entry.update(version=board['running_version'], ota_confirmed=not board['pending'],
                                 core_matches=board['core_sha256'] == initial_status['core_sha256'])
                    config = log / 'receiver.json'
                    token = json.loads(config.read_text(encoding='utf8'))['audio_token'] if config.exists() else ''
                    entry.update(sample(host, profile, log, DURATIONS[profile], audio_token=token))
                    if PROFILES[profile][0]:
                        code, mime, body, latency = http_get(host, '/camera')
                        entry['camera_page'] = {'http': code, 'mime': mime, 'ms': latency,
                                                'references_frame': b'/frame?' in body}
                        entry['checks']['browser_page'] = code == 200 and b'/frame?' in body
                    if resilience and profile == profiles[-1]:
                        entry['reboot'] = check_reboot(c, c.status())
                        entry['rollback'] = check_rollback(c, c.status(), log, version_stamp)
                except (OSError, RuntimeError, ValueError, http.client.HTTPException) as exc:
                    entry['error'] = str(exc)
                finally:
                    print('RESULT', profile, json.dumps({k: entry[k] for k in ('checks', 'qualification_passed', 'skipped', 'error', 'reboot', 'rollback') if k in entry}), flush=True)
                    write_json(log / 'result.json', entry)
                    write_json(folder / 'summary.json', report)
        report['completed'] = True
    except (OSError, RuntimeError, ValueError, http.client.HTTPException) as exc:
        report['error'] = str(exc)
        raise
    finally:
        report['finished_at'] = now()
        write_json(folder / 'summary.json', report)
        (folder / 'ota-requests.jsonl').write_text(
            ''.join(json.dumps(item) + '\n' for item in c.events), encoding='utf8')
    return folder


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--profile', action='append', choices=ALL_PROFILES, help='Repeat to select multiple profiles')
    parser.add_argument('--observe-seconds', type=int, choices=range(10, 301),
                        help='Collect physical input events using the currently installed sensor profile')
    parser.add_argument('--resilience', action='store_true', help='Also verify restart and intentional OTA rollback')
    parser.add_argument('--qualify-audio', type=int, metavar='SECONDS', choices=range(30, 301),
                        help='Check audio continuity in trial first, then run a sustained test; microphone precedes combined profiles')
    args = parser.parse_args()
    run(args.host, tuple(args.profile or ALL_PROFILES), args.observe_seconds, args.resilience, args.qualify_audio)
