"""Exercise the authenticated K10 A Dev transfer lifecycle through Wi-Fi HTTP."""

import argparse
import base64
from datetime import datetime
import json
import threading
import time

from ota_client import Client, LINK_ERRORS, ROOT, build_package
from validate_sensor_lab import get_frame, write_json


def chunk_request(upload, offset, data, filename='app.py'):
    return {'upload_id': upload['upload_id'], 'name': filename, 'offset': offset,
            'data': base64.b64encode(data).decode('ascii')}


def rejected(client, path, payload, reason):
    try:
        client.post(path, payload)
    except RuntimeError as error:
        if 'HTTP 400' in str(error) and reason in str(error):
            return str(error)
        raise
    raise RuntimeError('Board accepted a request expected to fail: ' + reason)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def make_probe(folder, stamp):
    source = folder / 'probe'
    source.mkdir()
    # A deterministic multi-chunk app runs with the display, camera and sound unused.
    code = "def start(board):\n    pass\n\ndef status():\n    return {'scenario': 'wifi-transport-probe'}\n"
    code += '# transfer test bytes\n' * 121
    (source / 'app.py').write_text(code, encoding='utf8')
    (source / 'payload.py').write_text("LABEL = 'multi-file OTA'\n", encoding='utf8')
    package = build_package(source, 'transport-' + stamp)
    write_json(folder / 'package.json', package)
    return package


def unchanged(client, original):
    current = client.status()
    require(current['running_version'] == original['running_version'] and not current['pending'],
            'The preceding app changed during an incomplete upload')
    require(current['core_sha256'] == original['core_sha256'], 'Resident file fingerprints changed')
    return current


def staged_requests(client, package, report):
    manifest = package['manifest']
    code = base64.b64decode(package['contents']['app.py'])
    upload = client.post('begin', manifest)
    try:
        first = chunk_request(upload, 0, code[:512])
        require(client.post('chunk', first)['offset'] == 512, 'First block was not acknowledged')
        report['duplicate_chunk'] = {'offset_after_retry': client.post('chunk', first)['offset']}
        require(report['duplicate_chunk']['offset_after_retry'] == 512, 'Exact retry advanced the offset')

        resumed = client.post('begin', manifest)
        require(resumed['upload_id'] == upload['upload_id'] and resumed['offsets']['app.py'] == 512,
                'A fresh connection did not find the staged block')
        report['reconnect_resume'] = {'offset': resumed['offsets']['app.py'], 'same_upload': True}

        other = dict(manifest, version=manifest['version'] + '-other')
        report['conflicting_manifest'] = rejected(client, 'begin', other, 'Another upload')
        report['out_of_order_chunk'] = rejected(client, 'chunk', chunk_request(upload, 1024, code[1024:1536]),
                                              'Out-of-order')
        report['changed_retry'] = rejected(client, 'chunk', chunk_request(upload, 0, b'X' + code[1:512]),
                                           'Conflicting retried chunk')
        report['incomplete_commit'] = rejected(client, 'commit', {'upload_id': upload['upload_id']}, 'Incomplete upload')
    finally:
        client.retry_post('abort', {})

    upload = client.retry_post('begin', manifest)
    try:
        code = b'X' + code[1:]
        for offset in range(0, len(code), 512):
            client.retry_post('chunk', chunk_request(upload, offset, code[offset:offset + 512]))
        data = base64.b64decode(package['contents']['payload.py'])
        client.retry_post('chunk', chunk_request(upload, 0, data, 'payload.py'))
        report['sha256_mismatch'] = rejected(client, 'commit', {'upload_id': upload['upload_id']}, 'SHA-256 mismatch')
    finally:
        client.retry_post('abort', {})


def partial_reboot(client, package, original, report):
    manifest = package['manifest']
    upload = client.retry_post('begin', manifest)
    code = base64.b64decode(package['contents']['app.py'])
    first = chunk_request(upload, 0, code[:512])
    client.retry_post('chunk', first)
    before = client.status()
    try:
        client.post('restart')
    except LINK_ERRORS:
        # The restart may already be scheduled when the HTTP response is lost.
        pass
    recovered = client.wait_application(original['running_version'], before['boot_id'])
    require(not recovered['upload_in_progress'], 'The reboot retained an incomplete upload session')
    require(recovered['core_sha256'] == original['core_sha256'], 'Resident file fingerprints changed after reboot')
    report['partial_reboot'] = {'before': before['boot_id'], 'after': recovered['boot_id'],
                                'active_version': recovered['running_version'],
                                'stale_session_rejected': rejected(client, 'chunk', first, 'Unknown upload')}


def run(host, watch_camera=False):
    stamp = datetime.now().astimezone().strftime('%Y%m%dT%H%M%S-%f')[:-3]
    folder = ROOT / '.local/wifi-transport' / stamp
    folder.mkdir(mode=0o700, parents=True)
    report = {'host': host, 'scope': 'Real board over Wi-Fi HTTP, USB unused', 'cases': {}, 'passed': False}
    samples = []
    stop = threading.Event()
    worker = None

    def watch():
        until = time.monotonic() + 70
        while not stop.is_set() and time.monotonic() < until:
            samples.append(get_frame(host))
            stop.wait(.9)

    client = Client(host)
    print('Evidence:', folder, flush=True)
    try:
        original = client.status()
        require(original['core_integrity'] and not original['pending'] and not original['upload_in_progress'],
                'K10 has an active upload, pending trial, or mismatched resident files')
        require(not original['running_version'] or original['healthy'], 'The current app is still starting')
        report['initial_version'] = original['running_version']
        report['initial_fingerprints'] = original['core_sha256']
        package = make_probe(folder, stamp)

        if watch_camera:
            initial_frame = get_frame(host)
            report['camera_before_probe'] = initial_frame
            if initial_frame['valid']:
                worker = threading.Thread(target=watch, daemon=True)
                worker.start()
            else:
                report['camera_concurrent_skipped'] = 'The current K10 app did not serve a frame'

        staged_requests(client, package, report['cases'])
        if worker:
            stop.set()
            worker.join(12)
            report['camera_frame_samples'] = samples
            report['camera_while_staging'] = {'ok': sum(row['valid'] for row in samples), 'total': len(samples)}
        mid = unchanged(client, original)
        require(not mid['upload_in_progress'], 'The cancelled upload is still active')
        report['cases']['cancel_keeps_active'] = True
        print('Passed incomplete upload, reconnect, duplicate, cancellation and checksum checks', flush=True)

        partial_reboot(client, package, original, report['cases'])
        result = client.deploy(package)
        trial = result['after']
        require(trial['application'].get('scenario') == 'wifi-transport-probe'
                and trial['core_sha256'] == original['core_sha256'] and not trial['pending'],
                'The small OTA probe failed confirmation')
        report['cases']['confirmed_probe'] = {'version': trial['running_version'], 'boot': trial['boot_id']}
        client.post('restart')
        rebooted = client.wait_application(trial['running_version'], trial['boot_id'])
        require(not rebooted['pending'] and rebooted['core_sha256'] == original['core_sha256'],
                'The confirmed probe did not persist cleanly')
        report['cases']['confirmed_reboot'] = rebooted['boot_id']
        restored = client.rollback()['after']
        require(restored['running_version'] == original['running_version']
                and restored['core_sha256'] == original['core_sha256'],
                'The prior app did not return after rollback')
        report['cases']['rollback'] = {'version': restored['running_version'], 'boot': restored['boot_id']}
        report['passed'] = True
        print('Passed reboot during staged upload, OTA activation, and rollback', flush=True)
    except Exception as exc:
        report['error'] = str(exc)
        raise
    finally:
        stop.set()
        if worker and worker.is_alive():
            worker.join(12)
        if samples:
            report['camera_frame_samples'] = samples
        report['finished_at'] = datetime.now().astimezone().isoformat()
        write_json(folder / 'summary.json', report)
        (folder / 'requests.jsonl').write_text(
            ''.join(json.dumps(event) + '\n' for event in client.events), encoding='utf8')
    return folder


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--camera', action='store_true',
                        help='Read the running app\'s camera while testing interrupted staging')
    args = parser.parse_args()
    run(args.host, args.camera)
