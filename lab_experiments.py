"""Repeat controlled cold-boot trials; retain serial evidence and recover silently."""
import argparse
from datetime import datetime, timezone
import json
import time
import uuid

import serial
import k10

SCENARIOS = ('baseline', 'allocation', 'camera', 'wifi', 'wifi_camera', 'camera_wifi')


def trial(port, scenario, folder, repeat):
    trial_id = uuid.uuid4().hex[:12]
    result = {'id': trial_id, 'scenario': scenario, 'repeat': repeat, 'events': [],
              'started': datetime.now(timezone.utc).isoformat(), 'recovered': False}
    # Use application RPC: Ctrl-C/raw REPL can be swallowed by LVGL callbacks.
    request = {'id': trial_id, 'method': 'lab_trial', 'params': {'id': trial_id, 'scenario': scenario}}
    with k10.open_port(port) as conn:
        conn.write(json.dumps(request).encode() + b'\n')
        ack_deadline = time.monotonic() + 20
        acknowledged = False
        ack_buffer = bytearray()
        while time.monotonic() < ack_deadline:
            ack_buffer.extend(conn.read(max(1, min(conn.in_waiting, 8192))))
            while b'\n' in ack_buffer:
                raw, _, ack_buffer = ack_buffer.partition(b'\n')
                line = raw.decode('utf8', 'replace').strip()
                if '@K10 ' in line:
                    try:
                        msg = json.loads(line.rsplit('@K10 ', 1)[1])
                    except ValueError:
                        continue
                    if msg.get('id') == trial_id:
                        if not msg.get('ok'):
                            raise RuntimeError(msg.get('error'))
                        acknowledged = True
                        break
            if acknowledged:
                break
        if not acknowledged:
            raise RuntimeError('Board did not acknowledge trial scheduling')
    deadline = time.monotonic() + 65
    pending = bytearray()
    with (folder / (trial_id + '.log')).open('w', encoding='utf8', buffering=1) as logfile:
        while time.monotonic() < deadline:
            try:
                with k10.open_port(port) as conn:
                    while time.monotonic() < deadline:
                        pending.extend(conn.read(max(1, min(conn.in_waiting, 8192))))
                        while b'\n' in pending:
                            line, _, pending = pending.partition(b'\n')
                            line = line.decode('utf8', 'replace').rstrip('\r')
                            logfile.write(line + '\n')
                            if line.startswith('@K10LAB '):
                                event = json.loads(line[8:])
                                if event.get('id') == trial_id:
                                    result['events'].append(event)
                                    print(scenario, repeat, event['stage'], flush=True)
                            if line.startswith('@K10 '):
                                msg = json.loads(line[5:])
                                if msg.get('type') == 'ready' and result['events']:
                                    result['recovered'] = True
                                    return finish(result, folder)
                        if len(pending) > 65536:
                            logfile.write(pending.decode('utf8', 'replace'))
                            pending.clear()
            except (serial.SerialException, OSError) as exc:
                logfile.write('USB reconnect: ' + str(exc) + '\n')
                pending.clear()
                time.sleep(1)
    return finish(result, folder)


def finish(result, folder):
    stages = [e['stage'] for e in result['events']]
    result['passed'] = 'complete' in stages
    result['last_stage'] = stages[-1] if stages else 'no_events'
    result['outcome'] = ('pass' if result['passed'] else 'harness_error' if not stages else
                         'exception' if 'failed' in stages else 'watchdog_or_timeout')
    (folder / (result['id'] + '.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True)
    parser.add_argument('--repeat', type=int, default=2, choices=range(1, 4))
    parser.add_argument('--scenarios', nargs='+', choices=SCENARIOS, default=list(SCENARIOS))
    args = parser.parse_args()
    folder = k10.LOCAL / ('experiments-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S'))
    folder.mkdir(parents=True)
    print('Evidence:', folder, flush=True)
    results = []
    for scenario in args.scenarios:
        for repeat in range(1, args.repeat + 1):
            result = trial(args.port, scenario, folder, repeat)
            results.append(result)
            (folder / 'summary.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf8')
            print('RESULT', scenario, repeat, result['outcome'], 'recovered', result['recovered'], flush=True)
            if not result['recovered']:
                print('STOP: board did not recover; inspect log and press RST.', flush=True)
                return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
