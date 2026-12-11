"""Retry the camera and microphone trial with optional read-only boot logging."""

import argparse
from datetime import datetime
from http.client import HTTPException
import json
from pathlib import Path
from threading import Event, Thread
import time

from ota_client import Client, ROOT, build_package
from validate_sensor_lab import make_package, qualify_audio, write_json


MARKERS = (b'K10_MEDIA', b'K10_CAMERA', b'K10_DEV', b'@K10BOOT', b'K10_SETUP_ERROR',
           b'assert failed', b'Guru Meditation', b'watchdog', b'cam_dma', b'vsync')


def listen(port, output, stop):
    import serial
    from k10 import open_port

    with output.open('w', encoding='utf8', buffering=1) as log:
        while not stop.is_set():
            try:
                with open_port(port) as connection:
                    while not stop.is_set():
                        line = connection.readline()
                        if line and any(marker in line for marker in MARKERS):
                            text = line.decode('utf-8', 'replace').strip()[:420]
                            log.write(datetime.now().astimezone().isoformat() + ' ' + text + '\n')
                            print('BOARD', text, flush=True)
            except (serial.SerialException, OSError):
                stop.wait(.5)


def ready(client, baseline, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            state = client.status()
            if state.get('core_ready') and state.get('core_integrity') and not state.get('pending'):
                if state.get('active_version') != baseline:
                    raise RuntimeError('Restore the qualified microphone version before adding the camera')
                return state
        except (OSError, HTTPException):
            pass
        time.sleep(1)
    raise TimeoutError('K10 did not return to A Dev over Wi-Fi')


def collect_trace(client, folder, stamp, trace_id):
    source = folder / 'trace-reader'
    source.mkdir()
    (source / 'app.py').write_text(
        "def start(board):\n"
        "    global trace\n"
        "    try:\n"
        "        with open('user_apps/media-startup.trace') as stream:\n"
        "            trace = stream.read(450)\n"
        "    except OSError:\n"
        "        trace = ''\n"
        "\n"
        "def status():\n"
        "    return {'media_trace': trace}\n",
        encoding='utf8',
    )
    package = build_package(source, 'media-trace-' + stamp)
    reading = client.deploy(package, trial_only=True)['after']
    try:
        trace = reading['application'].get('media_trace', '')
        lines = trace.splitlines()
        if not lines or lines[0] != trace_id:
            raise RuntimeError('No persistent startup trace for this trial')
        print(trace, flush=True)
        (folder / 'board-startup-trace.log').write_text(trace, encoding='utf8')
        return trace
    finally:
        # Never leave the log reader as the confirmed Run application.
        client.rollback()


def main(host, evidence, serial_port=None, wait_seconds=130, *, i2s_after_wifi=False):
    microphone = json.loads(evidence.read_text(encoding='utf8'))
    if not microphone.get('qualification_passed') or microphone.get('trial', {}).get('application', {}).get('profile') != 'microphone':
        raise ValueError('The microphone-only hardware result must pass qualification')
    baseline = microphone['trial']['active_version']
    stamp = datetime.now().strftime('%Y%m%dT%H%M%S%f')
    folder = ROOT / '.local/sensor-lab' / ('av-diagnostics-' + stamp)
    folder.mkdir(mode=0o700)
    client = Client(host)
    stop = Event()
    worker = None
    print('Evidence:', folder, flush=True)
    if serial_port:
        worker = Thread(target=listen, args=(serial_port, folder / 'serial-diagnostics.log', stop), daemon=True)
        worker.start()
    report = {'host': host, 'transport': 'Wi-Fi application deployment', 'serial_read_only': bool(serial_port),
              'microphone_evidence': str(evidence), 'i2s_after_wifi': i2s_after_wifi}
    version_stamp = stamp[:15] + '-' + stamp[-3:]
    try:
        report['before'] = ready(client, baseline, wait_seconds)
        package = make_package('audio_camera', folder, version_stamp, media_trace=stamp,
                               i2s_after_wifi=i2s_after_wifi)
        report.update(qualify_audio(client, host, 'audio_camera', folder, package, 70, report))
    except (OSError, RuntimeError, ValueError, HTTPException) as exc:
        report['error'] = str(exc)
    finally:
        if 'before' in report and not report.get('qualification_passed'):
            try:
                report['restored'] = ready(client, baseline, 75)
                report['media_trace'] = collect_trace(client, folder, version_stamp, stamp)
            except (OSError, RuntimeError, ValueError, HTTPException) as recovery_error:
                report['trace_error'] = str(recovery_error)
        stop.set()
        if worker:
            worker.join(2)
        write_json(folder / 'summary.json', report)
        (folder / 'requests.jsonl').write_text(''.join(json.dumps(event) + '\n' for event in client.events))
    print('Qualification:', report.get('qualification_passed', False), report.get('error', ''), flush=True)
    return report.get('qualification_passed', False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--microphone-result', required=True, type=Path)
    parser.add_argument('--serial-port')
    parser.add_argument('--i2s-after-wifi', action='store_true')
    args = parser.parse_args()
    raise SystemExit(0 if main(args.host, args.microphone_result, args.serial_port,
                              i2s_after_wifi=args.i2s_after_wifi) else 1)
