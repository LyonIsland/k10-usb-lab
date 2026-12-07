"""Real-board acceptance using Wi-Fi only; never opens a serial port."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import time

from ota_client import Client, build_package, ROOT


def run(host):
    client = Client(host)
    initial = client.status()
    if initial['running_version'] and not initial['running_version'].startswith(('blue-v1-', 'green-v2-')):
        raise RuntimeError('Existing non-demo application detected; automatic demo replacement stopped')
    tag = time.strftime('%Y%m%d%H%M%S')
    folder = ROOT / '.local/ota-validation' / tag
    folder.mkdir(parents=True)
    checks = []

    def record(name, **details):
        checks.append({'name': name, 'passed': True, **details})
        (folder / 'progress.json').write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding='utf8')
        print('PASS', name, flush=True)

    def core_unchanged(status):
        if status['core_sha256'] != initial['core_sha256']:
            raise AssertionError('Resident files changed')

    def rejected(name, fn, text):
        try:
            fn()
        except RuntimeError as error:
            if text not in str(error):
                raise
            record(name, response=str(error))
        else:
            raise AssertionError(name + ' unexpectedly accepted')

    def package(version, code):
        return {'manifest': {'format': 1, 'version': version, 'entry': 'app.py',
                            'files': [{'name': 'app.py', 'size': len(code), 'sha256': hashlib.sha256(code).hexdigest()}]},
                'contents': {'app.py': base64.b64encode(code).decode()}}

    try:
        original_key = client.key
        client.key = b'\x00' * 32
        try:
            rejected('unauthorized request rejected', lambda: client.post('abort'), '403')
        finally:
            client.key = original_key
        resident = build_package(ROOT / 'apps/blue', 'protected-' + tag)['manifest']
        resident['files'][0]['name'] = 'main.py'
        rejected('resident path rejected', lambda: client.post('begin', resident), '400')

        corrupt = package('corrupt-' + tag, b'def start(board):\n pass\n')
        upload = client.post('begin', corrupt['manifest'])
        item = corrupt['manifest']['files'][0]
        client.post('chunk', {'upload_id': upload['upload_id'], 'name': 'app.py', 'offset': 0,
                              'data': base64.b64encode(b'x' * item['size']).decode()})
        rejected('corrupt package rejected', lambda: client.post('commit', {'upload_id': upload['upload_id']}), 'SHA-256')
        assert client.status()['running_version'] == initial['running_version']
        client.post('abort')

        blue = build_package(ROOT / 'apps/blue', 'blue-v1-' + tag)
        green = build_package(ROOT / 'apps/green', 'green-v2-' + tag)
        client.deploy(blue)
        record('blue application uploaded and confirmed', version=blue['manifest']['version'])
        client.deploy(green)
        first = client.status()
        time.sleep(2)
        second = client.status()
        assert second['application']['transitions'] > first['application']['transitions']
        record('new green behavior executes', first=first['application'], second=second['application'])
        previous = client.status()
        client.post('restart')
        after = client.wait_application(green['manifest']['version'], previous['boot_id'])
        core_unchanged(after)
        record('application persists through Wi-Fi restart')

        rollback = client.rollback()
        assert rollback['after']['running_version'] == blue['manifest']['version']
        core_unchanged(rollback['after'])
        record('explicit rollback restores blue application')
        green['manifest']['version'] = 'green-v2-' + tag + '-r1'
        client.deploy(green)

        before_bad = client.status()
        broken = package('broken-' + tag, b"def start(board):\n raise RuntimeError('intentional OTA acceptance failure')\n")
        rejected('bad start automatically rejected', lambda: client.deploy(broken), 'rolled back')
        after_bad = client.wait_application(green['manifest']['version'], before_bad['boot_id'])
        core_unchanged(after_bad)
        record('bad application automatically restores green', recovery=after_bad['last_error'])

        partial = build_package(ROOT / 'apps/blue', 'interrupted-' + tag)
        upload = client.post('begin', partial['manifest'])
        raw = base64.b64decode(partial['contents']['app.py'])[:64]
        client.post('chunk', {'upload_id': upload['upload_id'], 'name': 'app.py', 'offset': 0, 'data': base64.b64encode(raw).decode()})
        before_reset = client.status()
        client.post('restart')
        after_reset = client.wait_application(green['manifest']['version'], before_reset['boot_id'])
        core_unchanged(after_reset)
        record('interrupted upload preserves active application')

        # Leave a known working previous version for the user's rollback button.
        blue['manifest']['version'] = 'blue-v1-' + tag + '-final'
        green['manifest']['version'] = 'green-v2-' + tag + '-final'
        client.deploy(blue)
        client.deploy(green)
        final = client.status()
        core_unchanged(final)
        record('final green application with blue rollback available', version=final['running_version'], previous=final['previous_version'])
        report = {'mode': 'REAL HARDWARE / Wi-Fi HTTP only', 'host': host, 'passed': True,
                  'initial': initial, 'final': final, 'checks': checks, 'events': client.events}
        (folder / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
        print('HARDWARE ACCEPTANCE PASSED:', folder, flush=True)
        return report
    except Exception as error:
        (folder / 'result.json').write_text(json.dumps({'mode': 'REAL HARDWARE / Wi-Fi HTTP only', 'passed': False,
            'error': str(error), 'checks': checks, 'events': client.events}, ensure_ascii=False, indent=2), encoding='utf8')
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    run(parser.parse_args().host)
