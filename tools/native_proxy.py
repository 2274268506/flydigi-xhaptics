# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit virtual-input/FF proxy. Never opens physical HID or forwards FF to it.

Created once per overlay supervisor session; its virtual controller survives
30-second motor-owner cycles. No virtual device is created on import.
"""
import argparse
import errno
import json
import os
from pathlib import Path
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time

NAME = 'Flydigi XHaptics Native Overlay'


def require_overlay_available():
    raise ValueError('原生叠加暂不可用：实机启用后实体输入被独占，尚未确认游戏可使用虚拟手柄；'
                     '请使用仅音频模式。需先完成不抓取输入的识别/映射验收后才能恢复此功能。')


class Effects:
    """Time-bounded FF_RUMBLE playback, replay delay/count, stop and global gain."""
    def __init__(self):
        self.effects, self.active = {}, {}
        self.gain = 65535

    def upload(self, key, strong, weak, length, delay):
        if type(key) is not int or not 0 <= key < 16 or not all(type(x) is int and 0 <= x <= 65535
                                       for x in (strong, weak, length, delay)):
            raise ValueError('invalid FF_RUMBLE effect')
        self.effects[key] = (strong, weak, length / 1000, delay / 1000)

    def play(self, key, count, now):
        if count <= 0:
            self.active.pop(key, None)
        elif key in self.effects:
            self.active[key] = (now, min(count, 32767))

    def erase(self, key):
        self.effects.pop(key, None)
        self.active.pop(key, None)

    def sample(self, now):
        strong = weak = 0
        for key, (start, repeats) in list(self.active.items()):
            if key not in self.effects:
                self.active.pop(key, None)
                continue
            left, right, duration, delay = self.effects[key]
            elapsed = now - start
            period = duration + delay
            if duration and elapsed >= period * repeats:
                self.active.pop(key, None)
                continue
            phase = elapsed % period if duration and period else elapsed
            if phase >= delay:
                strong += left
                weak += right
        return (round(min(65535, strong) * self.gain / 65535 * 255 / 65535),
                round(min(65535, weak) * self.gain / 65535 * 255 / 65535))


def connect_feedback(path):
    """Connect only to the current user's private socket, never a regular file."""
    path = Path(path)
    info = path.lstat()
    parent = path.parent.stat()
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid()
            or parent.st_uid != os.getuid() or parent.st_mode & 0o077):
        raise ValueError('native feedback socket must belong to this user in a private directory')
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.connect(str(path))
        _, uid, _ = struct.unpack('3i', client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid():
            raise ValueError('foreign native feedback owner')
        return client
    except BaseException:
        client.close()
        raise


class ProxyProcess:
    """Own only this session's helper; close waits for ungrab/device destruction."""
    def __init__(self, log, owner_fd):
        self.directory = tempfile.TemporaryDirectory(prefix='flydigi-native-')
        self.path = Path(self.directory.name) / 'feedback.sock'
        self.process = None
        try:
            self.process = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), '--create', '--socket', str(self.path)],
                stdout=subprocess.PIPE, stderr=log, pass_fds=(owner_fd,), start_new_session=True)
            if not select.select([self.process.stdout], [], [], 5)[0]:
                raise ValueError('native proxy did not become ready')
            ready = json.loads(self.process.stdout.readline(4097))
            if ready.get('event') != 'native_proxy_ready':
                raise ValueError('native proxy initialization failed; check native-proxy.log')
            self.ready = ready
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.send_signal(signal.SIGTERM)
            self.process.wait()
            self.process.stdout.close()
            self.process = None
        self.directory.cleanup()


def serve(path, stopping):
    require_overlay_available()
    # Optional dependency is deliberately imported only on explicit creation.
    from evdev import InputDevice, UInput, ecodes as ec
    from pressure_input import physical_input_node
    physical = InputDevice(str(physical_input_node()))
    virtual = server = None
    grabbed = False
    clients = []
    effects = Effects()
    parent_pid = os.getppid()
    try:
        caps = physical.capabilities(absinfo=True)
        if ec.BTN_GAMEPAD not in caps.get(ec.EV_KEY, []) or ec.EV_ABS not in caps:
            raise ValueError('native proxy requires the resolved physical gamepad, not keyboard/mouse')
        inputs = {key: caps[key] for key in (ec.EV_KEY, ec.EV_ABS) if key in caps}
        inputs[ec.EV_FF] = [ec.FF_RUMBLE, ec.FF_GAIN]
        physical.grab()
        grabbed = True
        virtual = UInput(inputs, name=NAME, vendor=0x0001, product=0x0001,
                         bustype=ec.BUS_VIRTUAL, phys='flydigi-xhaptics/native-overlay', max_effects=16)
        for code, info in caps.get(ec.EV_ABS, []):
            virtual.write(ec.EV_ABS, code, info.value)
        for code in physical.active_keys():
            virtual.write(ec.EV_KEY, code, 1)
        virtual.syn()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        os.chmod(path, 0o600)
        server.listen(2)
        server.setblocking(False)
        print(json.dumps({'event': 'native_proxy_ready', 'name': NAME, 'physical_input': physical.path,
                          'grabbed': True, 'physical_ff_forwarded': False}), flush=True)
        deadline = time.monotonic()
        while not stopping():
            # The supervisor is the parent. If it dies, release grab and destroy
            # the virtual pad; the physical output owner detects feedback EOF.
            if parent_pid == 1 or os.getppid() != parent_pid:
                break
            readable, _, _ = select.select([physical.fd, virtual.fd, server], [], [], .01)
            if physical.fd in readable:
                for event in physical.read():
                    if event.type == ec.EV_SYN and event.code == ec.SYN_DROPPED:
                        raise OSError('physical input lost events; stopping native proxy')
                    if event.type in (ec.EV_KEY, ec.EV_ABS):
                        virtual.write_event(event)
                    elif event.type == ec.EV_SYN and event.code == ec.SYN_REPORT:
                        virtual.syn()
            if virtual.fd in readable:
                for event in virtual.read():
                    if event.type == ec.EV_UINPUT and event.code == ec.UI_FF_UPLOAD:
                        upload = virtual.begin_upload(event.value)
                        try:
                            effect = upload.effect
                            if effect.type != ec.FF_RUMBLE:
                                upload.retval = -errno.EINVAL
                            else:
                                effects.upload(effect.id, effect.u.ff_rumble_effect.strong_magnitude,
                                               effect.u.ff_rumble_effect.weak_magnitude,
                                               effect.replay.length, effect.replay.delay)
                                upload.retval = 0
                        except ValueError:
                            upload.retval = -errno.EINVAL
                        finally:
                            virtual.end_upload(upload)
                    elif event.type == ec.EV_UINPUT and event.code == ec.UI_FF_ERASE:
                        erase = virtual.begin_erase(event.value)
                        try:
                            effects.erase(erase.effect_id)
                            erase.retval = 0
                        finally:
                            virtual.end_erase(erase)
                    elif event.type == ec.EV_FF:
                        if event.code == ec.FF_GAIN:
                            effects.gain = max(0, min(65535, event.value))
                        else:
                            effects.play(event.code, event.value, time.monotonic())
            if server in readable:
                client, _ = server.accept()
                _, uid, _ = struct.unpack('3i', client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if uid != os.getuid() or len(clients) >= 2:
                    client.close()
                else:
                    client.setblocking(False)
                    clients.append(client)
            now = time.monotonic()
            if now >= deadline:
                deadline = now + .02
                def pressure(code):
                    info = physical.absinfo(code)
                    return max(0, min(255, round((info.value - info.min) * 255 / max(1, info.max - info.min))))
                left, right = effects.sample(now)
                raw = (json.dumps({'event': 'virtual_rumble', 'monotonic_ns': time.monotonic_ns(),
                                   'left': left, 'right': right, 'left_pressure': pressure(ec.ABS_Z),
                                   'right_pressure': pressure(ec.ABS_RZ)}) + '\n').encode()
                for client in list(clients):
                    try:
                        if client.send(raw) != len(raw):
                            raise OSError('partial heartbeat write')
                    except OSError:
                        client.close()
                        clients.remove(client)
    finally:
        try:
            for client in clients:
                client.close()
            if server is not None:
                server.close()
        finally:
            try:
                if virtual is not None:
                    virtual.close()
            finally:
                try:
                    if grabbed:
                        physical.ungrab()
                finally:
                    physical.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--create', action='store_true')
    parser.add_argument('--socket', type=Path, required=True)
    args = parser.parse_args()
    if not args.create:
        parser.error('native input proxy requires explicit --create')
    try:
        require_overlay_available()
    except ValueError as exc:
        parser.error(str(exc))
    parent = args.socket.parent.stat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o077 or args.socket.exists():
        parser.error('requires a fresh socket in a private user-owned directory')
    stopped = False
    def stop(*_):
        nonlocal stopped
        stopped = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        serve(args.socket, lambda: stopped)
        return 0
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
