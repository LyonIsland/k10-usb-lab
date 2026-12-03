"""One-time USB bootstrap for a resident runtime; subsequent app updates use Wi-Fi."""
import argparse
import hashlib
import json
import secrets
import time

import k10
from console_server import Console


def transfer(port, source, name, backup):
    if k10.mp(port, 'eval', '%r in __import__("os").listdir()' % name, capture=True) == 'True':
        k10.mp(port, 'fs', 'cp', ':' + name, backup / name)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    temporary = '_dev_install.tmp'
    verify = k10.HASH_CODE + "\nif digest(%r) != %r: raise ValueError('Transfer checksum mismatch')\nos.rename(%r,%r)\nos.sync()\nif digest(%r) != %r: raise ValueError('Readback checksum mismatch')" % (temporary, digest, temporary, name, name, digest)
    k10.mp(port, 'fs', 'cp', source, ':' + temporary, '+', 'exec', verify)
    return digest


def install(port, expected_device=None):
    files = ('ota_runtime.py', 'lab_support.py')
    for name in files:
        compile((k10.ROOT / 'device' / name).read_bytes(), name, 'exec')
    folder = k10.run_dir()
    console = Console(port)
    try:
        console.rpc('lab_restart')
    finally:
        console.close_port()
        console.logfile.close()
        console.samples.close()
    time.sleep(1.5)
    device = k10.snapshot(port, folder, k10.FILES)
    if expected_device and device != expected_device:
        raise RuntimeError('Device identity mismatch; no installation performed')
    key_path = k10.LOCAL / 'dev-key.hex'
    exists = k10.mp(port, 'eval', "'dev.key' in __import__('os').listdir()", capture=True) == 'True'
    if exists:
        k10.mp(port, 'fs', 'cp', ':dev.key', key_path)
    else:
        key_path.write_text(secrets.token_hex(32), encoding='ascii')
        transfer(port, key_path, 'dev.key', folder)
    hashes = {}
    for name in files:
        hashes[name] = transfer(port, k10.ROOT / 'device' / name, name, folder)
    main_backup = folder / 'main-before-activation'
    main_backup.mkdir()
    k10.replace_file(port, 'main.py', k10.ROOT / 'firmware/main.py', main_backup, device)
    hashes['main.py'] = hashlib.sha256((k10.ROOT / 'firmware/main.py').read_bytes()).hexdigest()
    (folder / 'bootstrap.json').write_text(json.dumps({'device': device, 'resident_hashes': hashes, 'key_reused': exists}, indent=2))
    k10.mp(port, 'exec', "import os\nwith open('k1001_camera_audio.pending','w') as f:\n f.write('1')\nos.sync()", '+', 'reset')
    print('Resident runtime installed. Backup:', folder)
    print('Subsequent application packages must use ota_client.py over Wi-Fi.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True)
    parser.add_argument('--expected-device')
    args = parser.parse_args()
    install(args.port, args.expected_device)
