"""Install the silent telemetry extension with local backups and SHA-256 checks."""
import argparse
import hashlib
import json
import k10


def install(port):
    source = k10.ROOT / 'device' / 'lab_support.py'
    compile(source.read_bytes(), str(source), 'exec')
    compile((k10.ROOT / 'firmware/main.py').read_bytes(), 'main.py', 'exec')
    folder = k10.run_dir()
    device = k10.checked_id(port)
    exists = k10.mp(port, 'eval', "'lab_support.py' in __import__('os').listdir()", capture=True) == 'True'
    if exists:
        k10.mp(port, 'fs', 'cp', ':lab_support.py', folder / 'lab_support.py')
    wanted = hashlib.sha256(source.read_bytes()).hexdigest()
    code = k10.HASH_CODE + "\nif digest('_lab_support.tmp') != %r: raise ValueError('Hash mismatch')\nos.rename('_lab_support.tmp', 'lab_support.py')\nif digest('lab_support.py') != %r: raise ValueError('Readback mismatch')" % (wanted, wanted)
    k10.mp(port, 'fs', 'cp', source, ':_lab_support.tmp', '+', 'exec', code)
    (folder / 'support-install.json').write_text(json.dumps({'device': device, 'had_previous': exists, 'sha256': wanted}, indent=2))
    main_backup = folder / 'main-backup'
    main_backup.mkdir()
    k10.replace_file(port, 'main.py', k10.ROOT / 'firmware/main.py', main_backup, device)
    # Preserve recovery mode: telemetry does not retry the known hanging path.
    k10.mp(port, 'exec', "import os\nwith open('k1001_camera_audio.pending','w') as f:\n f.write('1')\nos.sync()", '+', 'reset')
    print('Silent telemetry installed; backup:', folder)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True)
    install(parser.parse_args().port)
