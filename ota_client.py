"""Wi-Fi-only application packages for the resident K10 development runtime."""
import argparse
import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
from pathlib import Path
import time
import uuid

ROOT = Path(__file__).resolve().parent
KEY_FILE = ROOT / '.local/dev-key.hex'


def build_package(folder, version):
    folder = Path(folder)
    files, contents = [], {}
    for path in sorted(folder.glob('*.py')):
        data = path.read_bytes()
        compile(data, path.name, 'exec')
        files.append({'name': path.name, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
        contents[path.name] = base64.b64encode(data).decode()
    package = {'manifest': {'format': 1, 'version': version, 'entry': 'app.py', 'files': files}, 'contents': contents}
    validate_package(package)
    return package


def validate_package(package):
    if not isinstance(package, dict) or not isinstance(package.get('contents'), dict) or not isinstance(package.get('manifest'), dict):
        raise ValueError('Expected a manifest and contents object')
    # Import the device's format validator without importing any board APIs.
    import ast
    tree = ast.parse((ROOT / 'device/ota_runtime.py').read_text(encoding='utf8'))
    selected = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'validate_manifest']
    scope = {'MAX_FILES': 6, 'MAX_FILE': 32768, 'MAX_PACKAGE': 65536,
             'CORE': ('main.py', 'lab_support.py', 'ota_runtime.py', 'project_program.py', 'forme_k10.py')}
    exec(compile(ast.Module(body=selected, type_ignores=[]), 'package-validator', 'exec'), scope)
    manifest = scope['validate_manifest'](package['manifest'])
    if set(package['contents']) != {f['name'] for f in manifest['files']}:
        raise ValueError('Package contents do not match manifest')
    for item in manifest['files']:
        data = base64.b64decode(package['contents'][item['name']], validate=True)
        if len(data) != item['size'] or hashlib.sha256(data).hexdigest() != item['sha256']:
            raise ValueError('Local package checksum mismatch')
        compile(data, item['name'], 'exec')
    if len(json.dumps(manifest, separators=(',', ':')).encode()) > 1024:
        raise ValueError('Manifest exceeds board HTTP limit')
    return package


class Client:
    def __init__(self, host, key_file=KEY_FILE):
        address = ipaddress.IPv4Address(host)
        if not address.is_private or address.is_unspecified or address.is_loopback:
            raise ValueError('Expected the board local IPv4 address')
        self.host = str(address)
        self.key = bytes.fromhex(Path(key_file).read_text().strip())
        if len(self.key) != 32:
            raise ValueError('Invalid development key')
        self.events = []

    def request(self, method, path, payload=None, signed=False):
        body = json.dumps(payload, separators=(',', ':')).encode() if payload is not None else b''
        if len(body) > 1024:
            raise ValueError('Request exceeds device limit')
        headers = {'Content-Type': 'application/json', 'Connection': 'close'}
        if signed:
            nonce = self.request('GET', '/dev/ota/challenge')['nonce']
            message = nonce.encode() + b'\n' + path.encode() + b'\n' + hashlib.sha256(body).hexdigest().encode()
            headers.update({'X-Dev-Nonce': nonce, 'X-Dev-Signature': hmac.new(self.key, message, hashlib.sha256).hexdigest()})
        conn = http.client.HTTPConnection(self.host, 80, timeout=6)
        start = time.monotonic()
        try:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            value = json.loads(response.read(32768))
            self.events.append({'method': method, 'path': path, 'status': response.status,
                                'elapsed_ms': round((time.monotonic() - start) * 1000, 1), 'sent_bytes': len(body)})
            if response.status != 200:
                raise RuntimeError('%s HTTP %s: %s' % (path, response.status, value.get('error', value)))
            return value
        finally:
            conn.close()

    def status(self):
        return self.request('GET', '/dev/ota/status')

    def post(self, path, payload=None):
        return self.request('POST', '/dev/ota/' + path, payload or {}, signed=True)

    def wait_application(self, version, previous_boot, timeout=60):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = self.status()
                if last['boot_id'] != previous_boot:
                    if last['running_version'] == version and (last['healthy'] or version is None):
                        return last
                    if last.get('last_error') and not last.get('pending') and last.get('active_version') != version:
                        raise RuntimeError('Device rolled back: ' + last['last_error'])
            except (OSError, http.client.HTTPException, ValueError):
                pass
            time.sleep(1)
        raise TimeoutError('Application did not become healthy: %r' % last)

    def deploy(self, package, progress=print):
        validate_package(package)
        before = self.status()
        manifest = package['manifest']
        progress('Wi-Fi upload: ' + manifest['version'])
        upload = self.post('begin', manifest)
        for item in manifest['files']:
            data = base64.b64decode(package['contents'][item['name']])
            resume_at = upload.get('offsets', {}).get(item['name'], 0)
            if type(resume_at) is not int or not 0 <= resume_at <= len(data):
                raise RuntimeError('Invalid resume offset')
            for offset in range(resume_at, len(data), 512):
                payload = {'upload_id': upload['upload_id'], 'name': item['name'], 'offset': offset,
                           'data': base64.b64encode(data[offset:offset + 512]).decode()}
                ack = self.post('chunk', payload)
                if ack['offset'] != min(offset + 512, len(data)):
                    raise RuntimeError('Unexpected chunk acknowledgment')
            progress('Verified upload bytes: %s (%d)' % (item['name'], len(data)))
        self.post('commit', {'upload_id': upload['upload_id']})
        trial = self.wait_application(manifest['version'], before['boot_id'])
        if trial['core_sha256'] != before['core_sha256']:
            raise RuntimeError('Resident component changed; refusing confirmation')
        self.post('confirm', {'version': manifest['version']})
        after = self.status()
        if after['pending'] or after['running_version'] != manifest['version']:
            raise RuntimeError('Confirmation did not persist')
        result = {'transport': 'Wi-Fi HTTP only', 'host': self.host, 'version': manifest['version'],
                  'before': before, 'after': after, 'resident_unchanged': True, 'events': self.events}
        folder = ROOT / '.local/ota-runs'
        folder.mkdir(parents=True, exist_ok=True)
        evidence = folder / (time.strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:6] + '.json')
        evidence.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
        progress('Confirmed application: ' + manifest['version'] + '; evidence: ' + str(evidence))
        return result

    def rollback(self):
        before = self.status()
        self.post('rollback')
        after = self.wait_application(before['previous_version'], before['boot_id'])
        return {'before': before, 'after': after, 'resident_unchanged': before['core_sha256'] == after['core_sha256']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='command', required=True)
    build = subs.add_parser('pack')
    build.add_argument('folder', type=Path)
    build.add_argument('--version', required=True)
    build.add_argument('--output', type=Path, required=True)
    for name in ('status', 'deploy', 'rollback'):
        sub = subs.add_parser(name)
        sub.add_argument('--host', required=True)
        if name == 'deploy':
            sub.add_argument('package', type=Path)
    args = parser.parse_args()
    if args.command == 'pack':
        package = build_package(args.folder, args.version)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(package, ensure_ascii=False, indent=2), encoding='utf8')
        print(args.output)
        return
    client = Client(args.host)
    if args.command == 'status':
        print(json.dumps(client.status(), ensure_ascii=False, indent=2))
    elif args.command == 'deploy':
        client.deploy(json.loads(args.package.read_text(encoding='utf8')))
    else:
        print(json.dumps(client.rollback(), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
