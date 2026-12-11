# SPDX-License-Identifier: GPL-3.0-or-later
"""Web entry for explicit PCM recording preparation.

Starts only `moonlight_observe.py --prepare`, which binds a private socket,
prints the client command and waits. The user runs that command in a terminal
and starts the stream. This module never launches Moonlight, opens audio
capture, or drives motor output. Stop sends SIGTERM so the observer saves its
summary and releases its socket.
"""
import os
import json
import hashlib
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import stat
from pathlib import Path

from session_record import identifier

ROOT = Path(__file__).resolve().parents[1]
MAX_SECONDS = 60
LOG_TAIL_BYTES = 4096


class PcmRecordController:
    def __init__(self, root=ROOT, runtime=None, continuous=False):
        self.root = Path(root).resolve()
        self.runtime = runtime
        self.continuous = bool(continuous)
        self.mutex = threading.Lock()
        self.child = None
        self.directory = None
        self.seconds = None
        self.forward_dir = None
        self.forward_socket = None

    def _running(self):
        return self.child is not None and self.child.poll() is None

    def _read_log(self):
        log = self.directory / 'prepare.log' if self.directory else None
        if log is None or not log.is_file():
            return '', ''
        size = log.stat().st_size
        with log.open('rb') as file:
            file.seek(max(0, size - 65536))
            text = file.read().decode('utf-8', errors='replace')
        command = ''
        for line in text.splitlines():
            if 'XHAPTICS_FEEDBACK_SOCKET=' in line:
                command = line.strip()
        if self.continuous:
            command = ''
        return command, text[-LOG_TAIL_BYTES:]

    def _status_locked(self):
        if self.child is None and not (self.continuous and self.forward_socket is not None):
            return {'active': False, 'message': '尚未准备录制。', 'command': '', 'consumer_command': '', 'log_tail': ''}
        code = self.child.poll() if self.child is not None else None
        command, tail = self._read_log()
        if self.continuous and self.forward_socket is not None:
            from moonlight_observe import client_command
            command = ' '.join(__import__('shlex').quote(part) for part in client_command(
                self.root / 'build/moonlight-vrr-compile/app/moonlight', self.forward_socket, 0,
                pcm=True, continuous=True))
        if code is None:
            message = ('PCM 连续转发器已就绪（最长 3600 秒）；先运行 Moonlight 命令，再完成输出门控并从持续游玩区启动。'
                       if self.continuous else 'PCM 有界录制准备已就绪。')
        else:
            message = '观察器已结束（返回码 %s）。结果保存在 %s。' % (code, self.directory)
        # The forward directory remains until a later preparation or service shutdown.
        consumer = ''
        consumer = ''  # Consumer is started and stopped by the authenticated RuntimeManager.
        return {'active': code is None, 'message': message, 'command': command,
                'consumer_command': consumer, 'forward_socket': str(self.forward_socket) if self.forward_socket else '',
                'seconds': self.seconds, 'log_tail': tail}

    def _cleanup_forward(self):
        if self.forward_dir is not None:
            # The continuous endpoint has a stable name for existing clients.
            # Its directory is private and is intentionally kept across sessions.
            if self.forward_dir != self._stable_forward_dir():
                shutil.rmtree(self.forward_dir, ignore_errors=True)
            self.forward_dir = None
            self.forward_socket = None

    def _stable_forward_dir(self):
        return Path(tempfile.gettempdir()) / ('xhaptics-pcm-' + str(os.getuid()))

    def _prepare_stable_forward_dir(self):
        directory = self._stable_forward_dir()
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            pass
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('稳定 PCM 目录必须属于当前用户且权限为 0700')
        return directory

    def status(self):
        with self.mutex:
            return self._status_locked()

    def prepare(self, request):
        if not isinstance(request, dict):
            raise ValueError('请求格式无效')
        continuous = request.get('mode') == 'continuous'
        seconds = request.get('seconds', 30)
        if continuous:
            manifest_path = self.root / 'evidence/moonlight-pcm-continuous-composite-20261210/build.json'
            try:
                manifest = json.loads(manifest_path.read_text())
                binary = self.root / manifest['binary']
                digest = hashlib.sha256(binary.read_bytes()).hexdigest()
            except (OSError, KeyError, ValueError) as exc:
                raise ValueError('连续 PCM 客户端构建清单不可用: ' + str(exc))
            if manifest.get('continuous_pcm_capability') is not True or digest != manifest.get('binary_sha256'):
                raise ValueError('当前 Moonlight 二进制与连续 PCM 能力清单不匹配；请先完成受验证的客户端构建')
        if not continuous and (isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= MAX_SECONDS):
            raise ValueError('录制时长必须为 1 至 %d 秒的整数' % MAX_SECONDS)
        if self.runtime is not None and self.runtime.status().get('active'):
            raise ValueError('输出正在运行，请先停止后再准备 PCM 录制')
        with self.mutex:
            if self._running():
                raise ValueError('已有 PCM 录制准备在进行中')
            directory = self.root / 'evidence' / identifier('ui-pcm-record')
            directory.mkdir(parents=True, exist_ok=False, mode=0o700)
            # The previous directory is no longer needed once a new recording is prepared.
            self._cleanup_forward()
            # Short private directory for the forward socket: Unix socket paths must stay under 108 bytes.
            forward_dir = self._prepare_stable_forward_dir() if continuous else Path(tempfile.mkdtemp(prefix='xhaptics-fwd-'))
            if not continuous:
                os.chmod(forward_dir, 0o700)
            self.forward_dir = forward_dir
            self.forward_socket = forward_dir / 'forward.sock'
            self.continuous = continuous
            self.seconds = None if continuous else seconds
            if continuous:
                self.directory = directory
                return self._status_locked()
            command = [sys.executable, str(self.root / 'tools/moonlight_observe.py'), '--prepare',
                       '--manifest', str(self.root / ('evidence/moonlight-pcm-continuous-composite-20261210/build.json' if continuous
                                                     else 'evidence/moonlight-pcm-recording-diagnostics-20261210/build.json')),
                       '--pcm-observation', *(['--continuous-pcm'] if continuous else ['--record-pcm-seconds', str(seconds)]),
                       '--forward-pcm', str(self.forward_socket),
                       '--seconds', '3600' if continuous else '30', '--wait-seconds', '600']
            with (directory / 'prepare.log').open('wb') as log:
                self.child = subprocess.Popen(command, cwd=self.root, stdin=subprocess.DEVNULL,
                                              stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            self.directory = directory
            return self._status_locked()

    def stop(self):
        with self.mutex:
            if self._running():
                self.child.send_signal(signal.SIGTERM)
                return {'active': True, 'message': '已发送停止信号，观察器将保存结果并释放连接。',
                        'command': '', 'log_tail': ''}
            if self.continuous and self.forward_socket is not None:
                self._cleanup_forward()
                self.continuous = False
                self.seconds = None
                return {'active': False, 'message': '连续 PCM 转发路径已清理。', 'command': '', 'log_tail': ''}
            return self._status_locked()

    def close(self):
        with self.mutex:
            if self._running():
                self.child.send_signal(signal.SIGTERM)
            self._cleanup_forward()
