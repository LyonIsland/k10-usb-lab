"""Observe a physical cover/uncover and then restore the previous B app."""

import argparse
from datetime import datetime
import json

from ota_client import Client, ROOT
from validate_sensor_lab import make_package, sample, write_json


def main(host, seconds):
    stamp = datetime.now().strftime('%Y%m%dT%H%M%S%f')
    folder = ROOT / '.local/sensor-lab' / ('light-stimulus-' + stamp)
    folder.mkdir(mode=0o700)
    client = Client(host)
    package = make_package('light', folder, stamp[:15] + '-' + stamp[-3:])
    result = {}
    try:
        trial = client.deploy(package, trial_only=True)['after']
        result['trial'] = trial
        if seconds > 40:
            result['temporary_confirmation'] = client.confirm_trial(trial)
        print('Ready: light', flush=True)
        try:
            result.update(sample(host, 'light', folder, seconds, frames=False))
            events = [event[2] for event in result['events'] if event[1] == 'output']
            result['checks']['dark_then_recovered'] = 'dark' in events and 'normal' in events[events.index('dark') + 1:]
        finally:
            current = client.status()
            if current['active_version'] == trial['active_version']:
                result['restored'] = client.rollback()['after']
            elif current['active_version'] == trial['previous_version']:
                result['restored'] = current
    finally:
        write_json(folder / 'summary.json', result)
        (folder / 'ota-requests.jsonl').write_text(''.join(json.dumps(event) + '\n' for event in client.events))
        print('Evidence:', folder, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--seconds', type=int, choices=range(20, 181), default=35)
    args = parser.parse_args()
    main(args.host, args.seconds)
