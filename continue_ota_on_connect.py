"""One-shot continuation for the authorized K10 only, with an expiry time."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

from serial.tools.list_ports import comports
import k10
from console_server import Console
from install_ota import install
from validate_ota_hardware import run as validate_hardware

EXPECTED_SERIAL = 'dcb4d92b4d34'
STATE_PATH = k10.LOCAL / 'ota-pending.json'
CONSOLE_URL = 'http://127.0.0.1:8766'


def write_state(state, message, **details):
    value = {'state': state, 'message': message, 'updated': datetime.now(timezone.utc).isoformat(),
             'expected_device': 'K10ID-' + EXPECTED_SERIAL, **details}
    temporary = STATE_PATH.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')
    temporary.replace(STATE_PATH)
    print(state, message, flush=True)


def board_port():
    for port in comports():
        serial = (port.serial_number or '').replace(':', '').replace('-', '').lower()
        if port.vid == 0x303A and port.pid == 0x1001 and serial == EXPECTED_SERIAL:
            return port.device
    return None


def console_action(action):
    state = json.load(urllib.request.urlopen(CONSOLE_URL + '/api/state', timeout=5))
    if state['busy']:
        raise RuntimeError('Console operation still active: ' + state['busy'])
    request = urllib.request.Request(CONSOLE_URL + '/api/action', data=json.dumps({'action': action}).encode(),
        headers={'Content-Type': 'application/json', 'Origin': CONSOLE_URL, 'X-K10-Token': state['token']})
    urllib.request.urlopen(request, timeout=5).read()
    for _ in range(150):
        state = json.load(urllib.request.urlopen(CONSOLE_URL + '/api/state', timeout=5))
        if not state['busy'] and state['paused'] == (action == 'pause'):
            return state
        time.sleep(.2)
    raise TimeoutError('Console did not complete ' + action)


def wait_ready(port, log_name='ota-bootstrap-boot.log'):
    deadline = time.monotonic() + 50
    with (k10.LOCAL / log_name).open('w', encoding='utf8', buffering=1) as log:
        while time.monotonic() < deadline:
            try:
                with k10.open_port(port) as conn:
                    pending = bytearray()
                    while time.monotonic() < deadline:
                        pending.extend(conn.read(max(1, min(conn.in_waiting, 8192))))
                        while b'\n' in pending:
                            line, _, pending = pending.partition(b'\n')
                            line = line.decode('utf8', 'replace').strip()
                            log.write(line + '\n')
                            if '@K10 ' in line:
                                try:
                                    packet = json.loads(line.rsplit('@K10 ', 1)[1])
                                except ValueError:
                                    continue
                                if packet.get('type') == 'ready':
                                    return
                        if len(pending) > 65536:
                            pending.clear()
            except OSError:
                time.sleep(1)
    raise TimeoutError('No ready event; see ' + log_name)


def find_board_host(port):
    console = Console(port)
    try:
        for _ in range(20):
            data, _, _ = console.rpc('lab_status')
            address = data.get('network', {}).get('lan')
            if address:
                return address
            time.sleep(2)
    finally:
        console.close_port()
        console.logfile.close()
        console.samples.close()
    raise RuntimeError('Board did not obtain a LAN address')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hours', type=float, default=12)
    args = parser.parse_args()
    if not 0 < args.hours <= 24:
        parser.error('Expiry must be within 24 hours')
    expiry = time.time() + args.hours * 3600
    selected, paused = None, False
    try:
        # Reserve USB before attachment: early console probes have stalled this
        # board during native initialization. Only listen until its ready event.
        previous_console = console_action('pause')
        paused = True
        write_state('waiting_for_device', '等待指定 K10 接回 USB，实板 OTA 尚未验收；USB 采样已暂停。', expires=datetime.fromtimestamp(expiry, timezone.utc).isoformat())
        while time.time() < expiry:
            selected = board_port()
            if selected:
                break
            time.sleep(.5)
        if not selected:
            write_state('expired', '等待已到期；未对设备执行安装或无线更新。')
            return 2
        write_state('waiting_for_ready', '已识别指定 K10，只监听启动，等待 ready 后再安装。', port=selected)
        wait_ready(selected, 'ota-preinstall-boot.log')
        write_state('bootstrapping', '已识别指定 K10，正在备份并安装常驻开发组件。', port=selected)
        install(selected, 'K10ID-' + EXPECTED_SERIAL)
        wait_ready(selected)
        host = find_board_host(selected)
        (k10.LOCAL / 'ota-device.json').write_text(json.dumps({'host': host, 'port': selected, 'device': 'K10ID-' + EXPECTED_SERIAL}, indent=2))
        # USB is closed from this point through completion of all OTA acceptance.
        write_state('wifi_validation', '引导已完成，正在仅通过 Wi-Fi 验证更新、新行为与回滚。', host=host)
        report = validate_hardware(host)
        write_state('complete', '实板 Wi-Fi 更新与回滚验收完成，常驻组件哈希保持一致。',
                    host=host, version=report['final']['running_version'], checks=len(report['checks']))
        return 0
    except Exception as error:
        write_state('failed', '自动流程停止，未标记实板验收通过。', error=str(error))
        return 1
    finally:
        if paused:
            try:
                if selected and previous_console['port'] != selected:
                    subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(k10.ROOT / 'stop-console.ps1')], check=True)
                    subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(k10.ROOT / 'start-console.ps1'), '-Port', selected], check=True)
                else:
                    console_action('resume')
            except Exception as error:
                print('Console resume failed:', error, flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
