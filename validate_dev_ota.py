"""Deploy a small heartbeat in A Dev over Wi-Fi and save the real-board evidence."""
import argparse
from datetime import datetime
import json
import time
import uuid

from ota_client import Client, ROOT, build_package


def validate(host):
    stamp = datetime.now().astimezone().strftime('%Y%m%dT%H%M%S')
    version = f'ota-smoke-{stamp}-{uuid.uuid4().hex[:6]}'
    folder = ROOT / '.local' / 'devkit-runs' / version
    folder.mkdir(parents=True, mode=0o700)
    summary = {'scenario': 'ota-smoke', 'transport': 'Wi-Fi HTTP', 'version': version,
               'started': datetime.now().astimezone().isoformat(), 'passed': False}
    client = None
    print('Evidence:', folder, flush=True)
    try:
        client = Client(host)
        package = build_package(ROOT / 'apps' / 'ota-smoke', version)
        result = client.deploy(package)
        before, confirmed = result['before'], result['after']
        time.sleep(1.4)
        heartbeat = client.status()
        first_tick = confirmed.get('application', {}).get('ticks', 0)
        second_tick = heartbeat.get('application', {}).get('ticks', 0)
        checks = {
            'new_confirmed_version': confirmed['boot_id'] != before['boot_id']
                                     and confirmed['running_version'] == version
                                     and not confirmed['pending'],
            'heartbeat_increased': heartbeat['application'].get('scenario') == 'ota-smoke'
                                   and second_tick > first_tick,
            'resident_files_unchanged': before['core_sha256'] == heartbeat['core_sha256'],
        }
        summary.update(before=before, confirmed=confirmed, heartbeat=heartbeat, checks=checks)
        if not all(checks.values()):
            raise RuntimeError('Failed checks: ' + ', '.join(k for k, v in checks.items() if not v))

        client.post('restart')
        restarted = client.wait_application(version, heartbeat['boot_id'], timeout=65)
        summary['restarted'] = restarted
        checks['confirmed_version_persisted'] = (restarted['boot_id'] != heartbeat['boot_id']
                                                 and not restarted['pending']
                                                 and restarted['running_version'] == version
                                                 and restarted['core_integrity']
                                                 and restarted['core_sha256'] == before['core_sha256']
                                                 and restarted['application'].get('scenario') == 'ota-smoke')
        if not checks['confirmed_version_persisted']:
            raise RuntimeError('Confirmed application did not survive an OTA restart')
        summary['passed'] = True
        print('Passed:', ', '.join(checks), flush=True)
        return summary
    except Exception as error:
        summary['error'] = str(error)
        raise
    finally:
        (folder / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n',
                                             encoding='utf8')
        (folder / 'requests.jsonl').write_text(
            ''.join(json.dumps(item) + '\n' for item in (client.events if client else [])),
            encoding='utf8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    validate(parser.parse_args().host)
