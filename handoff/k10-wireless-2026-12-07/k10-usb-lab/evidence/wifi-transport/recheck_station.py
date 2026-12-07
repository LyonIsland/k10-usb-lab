"""Drop only K10's station link once and measure recovery over Wi-Fi."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from ota_client import Client, LINK_ERRORS, build_package


PROBE = '''import time

def start(device):
    global web, connected_at, disconnected_at, outage_observed, recovered_at
    web = device._camera_web
    connected_at = disconnected_at = recovered_at = None
    outage_observed = False

def tick(board, now):
    global connected_at, disconnected_at, outage_observed, recovered_at
    if disconnected_at is not None:
        if recovered_at is None:
            if not web.wlan.isconnected():
                outage_observed = True
            elif outage_observed and web.ip:
                recovered_at = now
        return
    if web.ip and connected_at is None:
        connected_at = now
    if connected_at is not None and time.ticks_diff(now, connected_at) >= 25000:
        web.wlan.disconnect()
        disconnected_at = now

def status():
    return {'scenario': 'sta-reconnect', 'disconnected_at_ms': disconnected_at,
            'outage_observed': outage_observed,
            'recovery_ms': time.ticks_diff(recovered_at, disconnected_at) if recovered_at is not None else None}
'''


def main(host):
    start = datetime.now().astimezone()
    stamp = start.strftime('%Y%m%dT%H%M%S-%f')[:-3]
    folder = ROOT / '.local/wifi-transport' / ('sta-' + stamp)
    source = folder / 'source'
    source.mkdir(parents=True)
    (source / 'app.py').write_text(PROBE, encoding='utf-8')
    version = 'sta-' + stamp
    package = build_package(source, version)
    (folder / 'package.json').write_text(json.dumps(package, indent=2) + '\n')
    client = Client(host)
    trace = []
    result = {'started': start.isoformat(), 'host': host, 'passed': False}
    print('Evidence:', folder, flush=True)
    try:
        original = client.status()
        status = client.deploy(package)['after']
        deadline = time.monotonic() + 65
        while time.monotonic() < deadline:
            row = {'timestamp': datetime.now().astimezone().isoformat()}
            try:
                current = client.status()
                row.update(boot_id=current['boot_id'], application=current['application'])
                trace.append(row)
                recovery = current['application'].get('recovery_ms')
                if isinstance(recovery, int) and recovery > 0:
                    result.update(boot_before=status['boot_id'], boot_after=current['boot_id'], recovery_ms=recovery,
                                  passed=current['boot_id'] == status['boot_id'] and not current['pending'])
                    break
            except LINK_ERRORS as exc:
                row['error'] = type(exc).__name__
                trace.append(row)
            time.sleep(.5)
        if not result['passed']:
            raise RuntimeError('K10 did not confirm station recovery in the same boot')
        result['restored_version'] = client.rollback()['after']['running_version']
        if result['restored_version'] != original['running_version']:
            result['passed'] = False
            raise RuntimeError('Previous application did not return')
        print('Station recovered in %d ms without a board reboot' % result['recovery_ms'])
    except Exception as exc:
        result['error'] = str(exc)
        raise
    finally:
        result['finished'] = datetime.now().astimezone().isoformat()
        (folder / 'summary.json').write_text(json.dumps(result, indent=2) + '\n')
        (folder / 'trace.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in trace))
        (folder / 'requests.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in client.events))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    main(parser.parse_args().host)
