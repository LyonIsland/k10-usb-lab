"""Local USB camera diagnostics for the Forme K10. Run from the repository root."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import serial
from serial.tools.list_ports import comports

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / ".local"
FILES = tuple(sorted(p.name for p in (ROOT / "firmware").glob("*.py")))
FRAME_BYTES = 160 * 120 * 2


def run_dir():
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    path = LOCAL / (stamp + "-" + uuid.uuid4().hex[:8])
    path.mkdir(parents=True, mode=0o700)
    print("本次记录", path, flush=True)
    return path


def open_port(name):
    port = serial.Serial(baudrate=115200, timeout=0.15, write_timeout=2,
                         exclusive=True if os.name == "posix" else None)
    port.port = name
    port.dtr = port.rts = False
    port.open()
    return port


def frame_check(host, timeout=4):
    address = ipaddress.IPv4Address(host)
    if address.is_unspecified or address.is_multicast:
        raise ValueError("无可用 LAN 地址")
    # Numeric board address, no system proxy or redirects.
    with closing(http.client.HTTPConnection(str(address), 80, timeout=timeout)) as conn:
        conn.request("GET", "/frame", headers={"Cache-Control": "no-cache"})
        reply = conn.getresponse()
        data = reply.read(FRAME_BYTES + 1)
        if (reply.status != 200 or len(data) != FRAME_BYTES or
                reply.getheader("Content-Type", "").split(";")[0] != "application/octet-stream"):
            raise ValueError(f"/frame HTTP {reply.status}, {len(data)} bytes")
        return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def collect(args, folder):
    check = args.command in ("check", "cycle")
    until = time.monotonic() + args.seconds if args.seconds else float("inf")
    if check and args.seconds <= 0:
        raise ValueError("check 需要正的超时时间")
    last_error = "尚未收到本次 probe 回复"
    last_report = None
    frames = []
    with (folder / "serial.log").open("w", encoding="utf8", buffering=1) as log:
        def record(line):
            line = datetime.now().astimezone().isoformat(timespec="milliseconds") + " " + line
            print(line, flush=True)
            print(line, file=log)

        while time.monotonic() < until:
            try:
                with open_port(args.port) as port:
                    record("USB 已打开 " + args.port)
                    pending = bytearray()
                    next_probe = 0
                    request_id = None
                    while time.monotonic() < until:
                        if check and time.monotonic() >= next_probe:
                            request_id = uuid.uuid4().hex[:12]
                            req = {"id": request_id, "method": "probe", "params": {}}
                            port.write(json.dumps(req).encode() + b"\n")
                            next_probe = time.monotonic() + 2
                        pending.extend(port.read(max(1, min(port.in_waiting, 8192))))
                        while b"\n" in pending:
                            raw, _, pending = pending.partition(b"\n")
                            line = raw.decode("utf8", "replace").rstrip("\r")
                            record(line)
                            if not check or not line.startswith("@K10 "):
                                continue
                            try:
                                msg = json.loads(line[5:])
                            except ValueError:
                                continue
                            if isinstance(msg, dict) and msg.get("type") == "ready":
                                frames.clear()
                            if not request_id or not isinstance(msg, dict) or msg.get("id") != request_id:
                                continue
                            request_id = None
                            report = (msg.get("result") or {}).get("camera_boot_report")
                            if not isinstance(report, dict):
                                last_error = "当前程序未返回 camera_boot_report"
                                frames.clear()
                                continue
                            last_report = report
                            if report.get("boot") != "camera_first" or not report.get("fresh_frame"):
                                last_error = "本次启动未同时满足摄像头优先与实时取帧"
                                frames.clear()
                                continue
                            try:
                                frame = frame_check(args.host or report.get("lan") or "")
                            except (ValueError, OSError, http.client.HTTPException) as error:
                                frames.clear()
                                last_error = str(error)
                                record(last_error)
                                continue
                            frames.append(frame)
                            record(f"/frame {len(frames)}/3 {frame['bytes']} bytes")
                            if len(frames) == 3:
                                return {"pass": True, "report": report, "frames": frames}
                        if len(pending) > 65536:
                            record(pending.decode("utf8", "replace"))
                            pending.clear()
            except (serial.SerialException, OSError) as error:
                frames.clear()
                last_error = str(error)
                record("USB 等待重连 " + last_error)
                time.sleep(1)
    if check:
        return {"pass": False, "reason": last_error, "report": last_report, "frames": frames}
    return {"monitor_finished": True}


def mp(port, *args, capture=False):
    p = subprocess.run([sys.executable, "-m", "mpremote", "connect", port, *map(str, args)],
                       check=True, stdout=subprocess.PIPE if capture else None, timeout=120)
    return p.stdout.decode().strip() if capture else None


def identity(port):
    return mp(port, "eval", "'K10ID-' + __import__('binascii').hexlify(__import__('machine').unique_id()).decode()", capture=True).strip("'\r\n ")


def checked_id(port):
    import re
    value = identity(port)
    if not re.fullmatch(r"K10ID-[0-9a-f]{8,32}", value):
        raise ValueError("无法确认设备 ID")
    return value


def snapshot(port, folder, names):
    device = checked_id(port)
    commands = []
    for name in names:
        commands.extend(["fs", "cp", ":" + name, folder / name, "+"])
    mp(port, *commands[:-1])
    hashes = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest() for name in names}
    (folder / "snapshot.json").write_text(json.dumps({"device": device, "sha256": hashes}, indent=2))
    return device


HASH_CODE = """import hashlib, binascii, os
def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            chunk = f.read(1024)
            if not chunk:
                break
            h.update(chunk)
    return binascii.hexlify(h.digest()).decode()
"""


def replace_file(port, name, src, folder, expected_device=None):
    compile(src.read_bytes(), name, "exec")
    device = snapshot(port, folder, [name])
    if expected_device and expected_device != device:
        raise ValueError("该快照来自另一块板")
    original = hashlib.sha256((folder / name).read_bytes()).hexdigest()
    wanted = hashlib.sha256(src.read_bytes()).hexdigest()
    temp = "_lab_" + uuid.uuid4().hex[:12] + ".tmp"
    check = HASH_CODE + f"""
try:
    if binascii.hexlify(__import__('machine').unique_id()).decode() != {device[6:]!r}:
        raise ValueError('Device changed')
    if digest({name!r}) != {original!r} or digest({temp!r}) != {wanted!r}:
        raise ValueError('Source or staging hash mismatch')
    os.rename({temp!r}, {name!r})
    if digest({name!r}) != {wanted!r}:
        raise ValueError('Readback mismatch')
finally:
    if {temp!r} in os.listdir():
        os.remove({temp!r})
"""
    mp(port, "fs", "cp", src, ":" + temp, "+", "exec", check)
    print("读回校验成功", name, wanted)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("ports")
    for name in ("monitor", "check", "snapshot", "deploy", "restore", "restart", "cycle"):
        sub = subs.add_parser(name)
        sub.add_argument("--port", required=True)
        if name in ("monitor", "check", "cycle"):
            sub.add_argument("--seconds", type=int, default=0 if name == "monitor" else 60)
        if name in ("check", "cycle"):
            sub.add_argument("--host", help="覆盖板子 probe 回报的 LAN IPv4")
        if name in ("deploy", "restore"):
            sub.add_argument("file", choices=FILES)
        if name == "restore":
            sub.add_argument("snapshot", type=Path)
        if name in ("restart", "cycle"):
            sub.add_argument("--camera-first", action="store_true", help="清除音频按需版启动保护，再硬重启")
    args = parser.parse_args()
    if args.command == "ports":
        for p in comports():
            print(p.device, p.description, p.hwid)
        return 0
    folder = run_dir()
    if args.command in ("restart", "cycle"):
        commands = []
        if args.camera_first:
            commands = ["exec", "import os\np='k1001_camera_audio.pending'\nif p in os.listdir(): os.remove(p)", "+"]
        mp(args.port, *commands, "reset")
    if args.command in ("check", "monitor", "cycle"):
        result = collect(args, folder)
        report = json.dumps(result, indent=2, ensure_ascii=False)
        (folder / "result.json").write_text(report, encoding="utf8")
        print(report)
        return int(result.get("pass") is False)
    if args.command == "snapshot":
        snapshot(args.port, folder, FILES)
    elif args.command == "deploy":
        replace_file(args.port, args.file, ROOT / "firmware" / args.file, folder)
    elif args.command == "restore":
        metadata = json.loads((args.snapshot / "snapshot.json").read_text())
        src = args.snapshot / args.file
        if hashlib.sha256(src.read_bytes()).hexdigest() != metadata["sha256"][args.file]:
            raise ValueError("快照文件校验失败")
        replace_file(args.port, args.file, src, folder, metadata["device"])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
