"""Resident development runtime. OTA writes only the inactive user_apps slot."""
import os
import json
import time
import hashlib
import binascii
import machine

ROOT = 'user_apps'
STATE = 'dev_state.json'
KEY = 'dev.key'
MAX_FILE = 32768
MAX_PACKAGE = 65536
MAX_FILES = 6
CORE = ('main.py', 'lab_support.py', 'ota_runtime.py', 'project_program.py', 'forme_k10.py')


def digest(data):
    return binascii.hexlify(hashlib.sha256(data).digest()).decode()


def file_hash(path):
    h = hashlib.sha256()
    with open(path, 'rb') as source:
        while True:
            data = source.read(1024)
            if not data:
                break
            h.update(data)
    return binascii.hexlify(h.digest()).decode()


def save_json(path, value):
    with open(path + '.tmp', 'w') as out:
        out.write(json.dumps(value))
    os.sync()
    os.rename(path + '.tmp', path)
    os.sync()


def read_json(path, default=None):
    try:
        with open(path) as source:
            return json.loads(source.read(4096))
    except OSError:
        return default


def mac(key, message):
    # HMAC-SHA256, compatible with MicroPython without an hmac module.
    if len(key) > 64:
        key = hashlib.sha256(key).digest()
    key += b'\x00' * (64 - len(key))
    inner = bytes(bytearray([x ^ 0x36 for x in key]))
    outer = bytes(bytearray([x ^ 0x5c for x in key]))
    return binascii.hexlify(hashlib.sha256(outer + hashlib.sha256(inner + message).digest()).digest())


def same(a, b):
    if len(a) != len(b):
        return False
    difference = 0
    for x, y in zip(a, b):
        difference |= x ^ y
    return difference == 0


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or manifest.get('format') != 1 or manifest.get('entry') != 'app.py':
        raise ValueError('Expected format 1 and entry app.py')
    version = manifest.get('version')
    if not isinstance(version, str) or not 1 <= len(version) <= 40 or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-' for c in version):
        raise ValueError('Invalid version')
    files = manifest.get('files')
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise ValueError('Package must have 1-6 Python files')
    names, total = [], 0
    for item in files:
        if not isinstance(item, dict):
            raise ValueError('Each file manifest must be an object')
        name, size, checksum = item.get('name', ''), item.get('size'), item.get('sha256', '')
        if (not isinstance(name, str) or not name.endswith('.py') or len(name) > 40 or
                not name[0].isalpha() or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789_' for c in name[:-3]) or
                name in CORE or name in names or name == '__init__.py'):
            raise ValueError('Only unique application basenames are allowed; resident files are protected')
        if type(size) is not int or not 1 <= size <= MAX_FILE:
            raise ValueError('File size limit: 32 KiB')
        if not isinstance(checksum, str) or len(checksum) != 64 or any(c not in '0123456789abcdef' for c in checksum):
            raise ValueError('Invalid SHA-256')
        total += size
        names.append(name)
    if 'app.py' not in names or total > MAX_PACKAGE:
        raise ValueError('Missing app.py or package exceeds 64 KiB')
    return manifest


class Runtime:
    def __init__(self, board, development=True, launch_app=True):
        self.board = board
        self.development = development
        self.launch_app = launch_app
        self.web = board._camera_web
        self.original_route = self.web.route
        if development:
            with open(KEY) as source:
                self.key = binascii.unhexlify(source.read().strip())
            if len(self.key) != 32:
                raise ValueError('Invalid device development key')
        self.boot_id = binascii.hexlify(os.urandom(8)).decode()
        self.nonces = {}
        self.upload = None
        self.reset_at = None
        self.app = None
        self.app_status = {}
        self.running_version = None
        self.app_ticks = 0
        self.app_started = time.ticks_ms()
        self.last_status = self.app_started
        self.last_tick_us = None
        self.tick_budget_ms = 200
        self.core_hashes = {name: file_hash(name) for name in CORE}
        if development:
            for path in (ROOT, ROOT + '/a', ROOT + '/b'):
                try:
                    os.mkdir(path)
                except OSError:
                    pass
                if '__init__.py' not in os.listdir(path):
                    with open(path + '/__init__.py', 'w') as out:
                        out.write('')
        self.state = read_json(STATE, {'active': None, 'previous': None, 'pending': False, 'attempted': False, 'last_error': None})
        if development:
            if self.state.get('pending') and (self.state.get('attempted') or not launch_app):
                self.fallback('Trial restarted before confirmation', reboot=False)
            elif launch_app and self.state.get('active') and machine.reset_cause() == machine.WDT_RESET:
                self.fallback('Application watchdog reset', reboot=False)
            if launch_app:
                self.load_application()
            self.web.route = self.route
        else:
            if self.state.get('pending'):
                # Run the confirmed version while leaving the trial state for Dev.
                self.state.update(active=self.state.get('previous'), previous=None, pending=False)
            self.load_application()

    def needs_wifi(self):
        return bool(self.app and getattr(self.app, 'requires_wifi', True))

    def slot(self, name):
        if name not in ('a', 'b'):
            raise ValueError('Invalid application slot')
        return ROOT + '/' + name

    def manifest(self, slot):
        return read_json(self.slot(slot) + '/manifest.json') if slot else None

    def check_slot(self, slot):
        manifest = validate_manifest(self.manifest(slot))
        for item in manifest['files']:
            path = self.slot(slot) + '/' + item['name']
            if os.stat(path)[6] != item['size'] or file_hash(path) != item['sha256']:
                raise ValueError('Stored application checksum mismatch')
        return manifest

    def load_application(self):
        slot = self.state.get('active')
        if not slot:
            return
        try:
            manifest = self.check_slot(slot)
            if self.state.get('pending'):
                self.state['attempted'] = True
                save_json(STATE, self.state)
            module = __import__('user_apps.' + slot + '.app', None, None, ['start'])
            if not callable(getattr(module, 'start', None)):
                raise ValueError('Application must define start(board)')
            budget = getattr(module, 'tick_budget_ms', 200)
            if type(budget) is not int or not 200 <= budget <= 1500:
                raise ValueError('tick_budget_ms must be an integer from 200 to 1500')
            self.tick_budget_ms = budget
            self.app = module
            self.running_version = manifest['version']
            self.app_started = time.ticks_ms()
            module.start(self.board)
            print('K10_DEV running', self.running_version, slot)
        except Exception as error:
            self.fallback(type(error).__name__ + ': ' + str(error))

    def fallback(self, reason, reboot=True):
        if not self.development:
            self.app = None
            self.running_version = None
            self.app_status = {}
            self.state['last_error'] = str(reason)[:180]
            print('K10_RUN error', self.state['last_error'])
            return
        previous = self.state.get('previous')
        try:
            if previous:
                self.check_slot(previous)
        except Exception:
            previous = None
        self.app = None
        self.state.update(active=previous, previous=None, pending=False, attempted=False, last_error=str(reason)[:180])
        save_json(STATE, self.state)
        print('K10_DEV rollback', self.state['last_error'])
        if reboot:
            self.reset_at = time.ticks_add(time.ticks_ms(), 1200)

    def healthy(self):
        return bool(self.app and self.app_ticks >= 10 and time.ticks_diff(time.ticks_ms(), self.app_started) >= 3000 and self.reset_at is None)

    def status(self):
        active = self.manifest(self.state.get('active'))
        previous = self.manifest(self.state.get('previous'))
        current_core = {name: file_hash(name) for name in CORE}
        return {'protocol': 1, 'boot_id': self.boot_id, 'core_ready': True,
                'core_sha256': current_core, 'core_integrity': current_core == self.core_hashes,
                'active_slot': self.state.get('active'),
                'active_version': active['version'] if active else None,
                'previous_version': previous['version'] if previous else None,
                'running_version': self.running_version, 'healthy': self.healthy(),
                'pending': self.state.get('pending', False), 'last_error': self.state.get('last_error'),
                'app_ticks': self.app_ticks, 'app_tick_us': self.last_tick_us,
                'tick_budget_ms': self.tick_budget_ms,
                'application': self.app_status, 'upload_in_progress': bool(self.upload),
                'limits': {'package_bytes': MAX_PACKAGE, 'file_bytes': MAX_FILE, 'chunk_bytes': 512, 'files': MAX_FILES}}

    def tick(self):
        now = time.ticks_ms()
        if self.reset_at is not None:
            elapsed = time.ticks_diff(now, self.reset_at)
            if elapsed >= 0 and (not any(c.get('parts') for c in self.web.clients) or elapsed > 3000):
                restart = getattr(self.board, 'restart_development', machine.reset)
                restart()
            return
        if self.state.get('pending') and time.ticks_diff(now, self.app_started) > 60000:
            self.fallback('Trial not confirmed within 60 seconds')
            return
        if not self.app:
            return
        try:
            started = time.ticks_us()
            fn = getattr(self.app, 'tick', None)
            if fn:
                fn(self.board, now)
            self.last_tick_us = time.ticks_diff(time.ticks_us(), started)
            if self.last_tick_us > self.tick_budget_ms * 1000:
                raise RuntimeError('Application tick took %d ms (limit %d ms)' %
                                   (self.last_tick_us // 1000, self.tick_budget_ms))
            self.app_ticks += 1
            if time.ticks_diff(now, self.last_status) >= 1000:
                self.last_status = now
                fn = getattr(self.app, 'status', None)
                value = fn() if fn else {}
                if not isinstance(value, dict) or len(json.dumps(value)) > 512:
                    raise ValueError('Application status must be a small JSON object')
                self.app_status = value
        except Exception as error:
            self.fallback(type(error).__name__ + ': ' + str(error))

    def authenticate(self, path, headers, body):
        nonce = headers.get(b'x-dev-nonce', b'')
        stamp = self.nonces.get(nonce)
        if stamp is None or time.ticks_diff(time.ticks_ms(), stamp) > 30000:
            return False
        message = nonce + b'\n' + path + b'\n' + digest(body).encode()
        if not same(mac(self.key, message), headers.get(b'x-dev-signature', b'')):
            return False
        del self.nonces[nonce]
        return True

    def begin(self, manifest):
        validate_manifest(manifest)
        if self.state.get('pending') or self.reset_at is not None:
            raise ValueError('Confirm or roll back the current trial first')
        if self.upload:
            if self.upload['manifest'] == manifest:
                return {'upload_id': self.upload['id'], 'slot': self.upload['slot'], 'offsets': self.upload['offsets']}
            raise ValueError('Another upload is in progress; abort it first')
        active = self.manifest(self.state.get('active'))
        if active and active['version'] == manifest['version']:
            raise ValueError('Use a new version identifier')
        target = 'b' if self.state.get('active') == 'a' else 'a'
        folder = self.slot(target)
        disk = os.statvfs(folder)
        reclaimable = sum(os.stat(folder + '/' + n)[6] for n in os.listdir(folder) if n != '__init__.py')
        if sum(f['size'] for f in manifest['files']) + 8192 > disk[1] * disk[3] + reclaimable:
            raise ValueError('Insufficient application storage')
        # Retire the old fallback before erasing it, including across power loss.
        self.state['previous'] = None
        save_json(STATE, self.state)
        # Only ever clear files in the fixed inactive application directory.
        for name in os.listdir(folder):
            if name != '__init__.py':
                os.remove(folder + '/' + name)
        self.upload = {'id': binascii.hexlify(os.urandom(8)).decode(), 'slot': target,
                       'manifest': manifest, 'offsets': {f['name']: 0 for f in manifest['files']}}
        for item in manifest['files']:
            with open(folder + '/' + item['name'], 'wb') as out:
                pass
        return {'upload_id': self.upload['id'], 'slot': target, 'offsets': self.upload['offsets']}

    def chunk(self, payload):
        upload = self.upload
        if not upload or payload.get('upload_id') != upload['id']:
            raise ValueError('Unknown upload')
        name, offset = payload.get('name'), payload.get('offset')
        item = None
        for candidate in upload['manifest']['files']:
            if candidate['name'] == name:
                item = candidate
                break
        if item is None or type(offset) is not int:
            raise ValueError('Invalid file or offset')
        encoded = payload.get('data', '')
        if not isinstance(encoded, str) or len(encoded) > 684:
            raise ValueError('Chunk too large')
        data = binascii.a2b_base64(encoded)
        if not 1 <= len(data) <= 512 or offset < 0 or offset + len(data) > item['size']:
            raise ValueError('Invalid chunk bounds')
        current = upload['offsets'][name]
        path = self.slot(upload['slot']) + '/' + name
        if offset < current and offset + len(data) <= current:
            with open(path, 'rb') as source:
                source.seek(offset)
                if source.read(len(data)) != data:
                    raise ValueError('Conflicting retried chunk')
        elif offset == current:
            with open(path, 'ab') as out:
                out.write(data)
            upload['offsets'][name] += len(data)
        else:
            raise ValueError('Out-of-order chunk')
        return {'offset': upload['offsets'][name]}

    def commit(self, payload):
        upload = self.upload
        if not upload or payload.get('upload_id') != upload['id']:
            raise ValueError('Unknown upload')
        for item in upload['manifest']['files']:
            path = self.slot(upload['slot']) + '/' + item['name']
            if upload['offsets'][item['name']] != item['size'] or file_hash(path) != item['sha256']:
                raise ValueError('Incomplete upload or SHA-256 mismatch')
            with open(path) as source:
                compile(source.read(), item['name'], 'exec')
        save_json(self.slot(upload['slot']) + '/manifest.json', upload['manifest'])
        self.state.update(previous=self.state.get('active'), active=upload['slot'], pending=True,
                          attempted=False, last_error=None, upload_id=upload['id'])
        save_json(STATE, self.state)
        version = upload['manifest']['version']
        self.upload = None
        self.launch_app = True
        self.reset_at = time.ticks_add(time.ticks_ms(), 1200)
        return {'accepted': True, 'version': version}

    def dispatch(self, path, payload):
        if path == b'/dev/ota/begin':
            return self.begin(payload)
        if path == b'/dev/ota/chunk':
            return self.chunk(payload)
        if path == b'/dev/ota/commit':
            return self.commit(payload)
        if path == b'/dev/ota/abort':
            self.upload = None
            return {'aborted': True}
        if path == b'/dev/ota/confirm':
            if not self.healthy() or payload.get('version') != self.running_version:
                raise ValueError('Requested application is not healthy')
            if {name: file_hash(name) for name in CORE} != self.core_hashes:
                raise ValueError('Resident component integrity changed; confirmation refused')
            self.state.update(pending=False, attempted=False)
            save_json(STATE, self.state)
            return {'confirmed': self.running_version}
        if path == b'/dev/ota/rollback':
            if self.upload:
                raise ValueError('Abort the upload before rollback')
            previous = self.state.get('previous')
            if previous:
                self.check_slot(previous)
            self.fallback('User requested rollback')
            return {'accepted': True}
        if path == b'/dev/ota/restart':
            self.reset_at = time.ticks_add(time.ticks_ms(), 1200)
            return {'accepted': True}
        raise ValueError('Unknown development endpoint')

    def route(self, client):
        method, path, headers, body = client['parsed']
        if not path.startswith(b'/dev/ota/'):
            return self.original_route(client)
        if method == b'GET' and path == b'/dev/ota/status':
            return self.web.json_response(client, '200 OK', self.status())
        if method == b'GET' and path == b'/dev/ota/challenge':
            now = time.ticks_ms()
            self.nonces = {n: t for n, t in self.nonces.items() if time.ticks_diff(now, t) < 30000}
            if len(self.nonces) >= 4:
                self.nonces = {}
            nonce = binascii.hexlify(os.urandom(16))
            self.nonces[nonce] = now
            return self.web.json_response(client, '200 OK', {'nonce': nonce.decode()})
        if method != b'POST' or not self.authenticate(path, headers, body):
            return self.web.json_response(client, '403 Forbidden', {'error': 'Development authorization required'})
        try:
            value = json.loads(body)
            if not isinstance(value, dict):
                raise ValueError('Expected JSON object')
            result = self.dispatch(path, value)
            self.web.json_response(client, '200 OK', result)
        except Exception as error:
            self.web.json_response(client, '400 Bad Request', {'error': str(error)[:180]})
