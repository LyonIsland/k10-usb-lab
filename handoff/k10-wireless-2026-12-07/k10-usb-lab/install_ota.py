"""Install the A Dev receiver once over USB. Applications then deploy over Wi-Fi."""
import argparse
import ast
import hashlib
import json
import os
import secrets

import k10


def transfer(port, source, name, device):
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    temporary = '_dev_' + secrets.token_hex(6) + '.tmp'
    verify = k10.HASH_CODE + f"""
try:
    if binascii.hexlify(__import__('machine').unique_id()).decode() != {device[6:]!r}:
        raise ValueError('Device changed')
    if digest({temporary!r}) != {digest!r}:
        raise ValueError('Transfer checksum mismatch')
    os.rename({temporary!r}, {name!r})
    os.sync()
    if digest({name!r}) != {digest!r}:
        raise ValueError('Readback checksum mismatch')
finally:
    if {temporary!r} in os.listdir():
        os.remove({temporary!r})
"""
    k10.mp(port, 'fs', 'cp', source, ':' + temporary, '+', 'exec', verify)
    return digest


def private_text(path, content):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as out:
        if hasattr(os, 'fchmod'):
            os.fchmod(out.fileno(), 0o600)
        out.write(content)


def install(port, expected_device=None):
    device = k10.checked_id(port)
    if expected_device and device != expected_device:
        raise RuntimeError('Device identity mismatch; no installation performed')

    existing = set(ast.literal_eval(k10.mp(port, 'eval', '__import__("os").listdir()', capture=True)))
    if 'main.py' not in existing:
        raise RuntimeError('Expected a prepared K10 MicroPython application with main.py')

    sources = {name: k10.ROOT / 'device' / name for name in ('ota_runtime.py', 'lab_support.py')}
    for name in k10.FILES:
        if name not in existing:
            sources[name] = k10.ROOT / 'firmware' / name
    # Keep the existing board adapter and network configuration on prepared boards.
    # Write the new main only after the receiver, helper and key are verified.
    sources['main.py'] = k10.ROOT / 'firmware/main.py'
    for name, source in sources.items():
        compile(source.read_bytes(), name, 'exec')

    folder = k10.run_dir()
    backup = folder / 'before-install'
    backup.mkdir(mode=0o700)
    snapshot_names = tuple(sorted(existing & (set(k10.FILES) | {'lab_support.py', 'ota_runtime.py'})))
    if k10.snapshot(port, backup, snapshot_names) != device:
        raise RuntimeError('Device changed while saving the backup')
    print('Saved application backup:', backup, flush=True)

    key_file = folder / 'dev-key.hex'
    if 'dev.key' in existing:
        k10.mp(port, 'fs', 'cp', ':dev.key', key_file)
        os.chmod(key_file, 0o600)
    else:
        private_text(key_file, secrets.token_hex(32))
    key = key_file.read_text(encoding='ascii').strip()
    if len(bytes.fromhex(key)) != 32:
        raise ValueError('Invalid device development key')
    if 'dev.key' not in existing:
        transfer(port, key_file, 'dev.key', device)

    hashes = {}
    for name, source in sources.items():
        hashes[name] = transfer(port, source, name, device)
        print('Verified on device:', name, flush=True)

    host_key = k10.LOCAL / 'dev-key.hex'
    if host_key.exists() and host_key.read_text(encoding='ascii').strip() != key:
        private_text(folder / 'previous-host-key.hex', host_key.read_text(encoding='ascii'))
    private_text(host_key, key)
    (folder / 'bootstrap.json').write_text(json.dumps({
        'device': device, 'resident_hashes': hashes, 'key_reused': 'dev.key' in existing,
        'application_backup': str(backup),
    }, indent=2) + '\n', encoding='utf8')
    k10.mp(port, 'reset')
    print('Resident receiver installed. Select A on the K10 before Wi-Fi deployment.', flush=True)
    return folder


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True)
    parser.add_argument('--expected-device')
    args = parser.parse_args()
    install(args.port, args.expected_device)
