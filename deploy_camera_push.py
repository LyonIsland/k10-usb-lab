"""Deploy and verify the K10 A Dev camera feed without opening USB."""
import argparse
from datetime import datetime
import ipaddress
import json
import shutil
import time
from urllib.parse import urlsplit
from urllib.request import urlopen
import uuid

import ota_client


def deploy(board, host, port, view_url, viewer_port):
    host = str(ipaddress.IPv4Address(host))
    url = urlsplit(view_url)
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
        raise ValueError('Expected an HTTP viewing URL')
    root = ota_client.ROOT / '.local' / 'camera-public'
    version = datetime.now().astimezone().strftime('camera-push-%Y%m%dT%H%M%S-') + uuid.uuid4().hex[:4]
    folder = root / version
    folder.mkdir(mode=0o700)
    shutil.copyfile(ota_client.ROOT / 'apps/camera_push/app.py', folder / 'app.py')
    cfg = {'HOST': host, 'PORT': port, 'UPLOAD_TOKEN': (root / 'upload-key.hex').read_text().strip(),
           'VIEW_URL': view_url}
    (folder / 'settings.py').write_text(''.join(f'{k} = {v!r}\n' for k, v in cfg.items()))
    status_url = 'http://127.0.0.1:%d/state' % viewer_port
    with urlopen(status_url, timeout=4) as response:
        initial_frames = json.load(response)['frames']
    client = ota_client.Client(board)
    report = {'version': version, 'viewer': view_url, 'initial_relay_frames': initial_frames, 'passed': False}
    try:
        report['deployment'] = client.deploy(ota_client.build_package(folder, version))
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            status = client.status()
            app = status.get('application', {})
            with urlopen(status_url, timeout=4) as response:
                relay = json.load(response)
            report.update(camera=app, relay=relay)
            if (status.get('running_version') == version and app.get('frames', 0) >= 2
                    and app.get('displayed_url') and relay['fresh']
                    and relay['frames'] >= initial_frames + 2):
                report['passed'] = True
                print('Camera pushed', app['frames'], 'frames. Displayed URL:', app.get('displayed_url'), flush=True)
                return
            time.sleep(1)
        raise RuntimeError('Waiting for two fresh camera frames timed out: %r' % report.get('camera'))
    except Exception as exc:
        report['error'] = str(exc)
        try:
            report['board_status'] = client.status()
        except (OSError, RuntimeError):
            pass
        raise
    finally:
        (folder / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
        print('Evidence:', folder / 'summary.json', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--board', required=True)
    parser.add_argument('--relay', required=True)
    parser.add_argument('--view-url', required=True)
    parser.add_argument('--upload-port', type=int, default=8768)
    parser.add_argument('--viewer-port', type=int, default=8769)
    args = parser.parse_args()
    deploy(args.board, args.relay, args.upload_port, args.view_url, args.viewer_port)
