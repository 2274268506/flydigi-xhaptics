# SPDX-License-Identifier: GPL-3.0-or-later
"""Discover and launch the integrated client; never own or stop motor output.

Caller serializes launch operations. Discovered processes are inspected only.
"""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
from session_errors import RuntimeConflict


def find_moonlight_clients(binary, command=None, proc_root=Path('/proc')):
    """Inspect same-user VRR clients without taking ownership of them."""
    wanted = {}
    for arg in shlex.split(command or ''):
        if arg.startswith('XHAPTICS_FEEDBACK_') and '=' in arg:
            key, value = arg.split('=', 1)
            wanted[key] = value
    clients = []
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return clients
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            executable = os.readlink(entry / 'exe')
            replaced = executable.endswith(' (deleted)')
            executable_path = Path(executable.removesuffix(' (deleted)'))
            if entry.stat().st_uid != os.getuid() or executable_path.resolve() != binary.resolve(strict=True):
                continue
            environment = (entry / 'environ').read_bytes().split(b'\0')
            values = dict(item.split(b'=', 1) for item in environment if b'=' in item and item.startswith(b'XHAPTICS_FEEDBACK_'))
            matches = bool(wanted) and all(values.get(k.encode()) == v.encode() for k, v in wanted.items())
            client = {'pid': int(entry.name), 'current_session': matches and not replaced}
            if replaced:
                client['needs_restart'] = True
            clients.append(client)
        except (OSError, ValueError):
            continue
    return clients


class MoonlightClient:
    def __init__(self, root):
        self.root = Path(root)
        self.process = None
        self.command = None

    def open(self, command, log_directory):
        binary = self.root / 'build/moonlight-vrr-compile/app/moonlight'
        manifest_path = self.root / 'evidence/moonlight-pcm-continuous-composite-20261210/build.json'
        try:
            record = json.loads(manifest_path.read_text())
            if hashlib.sha256(binary.read_bytes()).hexdigest() != record.get('binary_sha256'):
                raise RuntimeConflict('VRR客户端与PCM构建记录不匹配，请检查构建')
        except (OSError, ValueError) as exc:
            raise RuntimeConflict('无法验证集成PCM的VRR客户端：' + str(exc)) from exc
        clients = find_moonlight_clients(binary, command)
        if any(client.get('needs_restart') for client in clients):
            raise RuntimeConflict('Moonlight 客户端已更新，当前进程仍运行旧版。请完全退出 Moonlight 后重新打开，以加载 Select 触摸板映射。')
        if self.process is not None and self.process.poll() is None:
            if self.command == command:
                return {'message':'Moonlight 已打开，请切换到客户端选择游戏。'}
            raise RuntimeConflict('已打开的 Moonlight 属于旧连接，请先退出该客户端，再点击“打开 Moonlight”连接当前会话。')
        if any(client['current_session'] for client in clients):
            return {'message': '已发现连接当前会话的 Moonlight，请切换到客户端选择游戏。'}
        if clients:
            raise RuntimeConflict('发现已运行的 VRR Moonlight，但它未连接当前会话。请先退出旧客户端，再打开 Moonlight。')
        log_directory.mkdir(parents=True, exist_ok=True)
        log_path = log_directory / 'moonlight.log'
        with log_path.open('ab') as log:
            self.process = subprocess.Popen(shlex.split(command), cwd=self.root,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            self.command = command
        return {'message':'已启动 PCM VRR 客户端，请选择游戏或桌面。'}
