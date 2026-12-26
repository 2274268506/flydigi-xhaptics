# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, asynchronous full-band processing. No HID or audio storage."""
from collections import deque
import math
import os
from pathlib import Path
import queue
import struct
import subprocess
import threading
import time

from win_dsp import HEADER, MAX_AGE_NS
from vad import VoiceDetector

ENGINES = ('bass', 'hpss', 'custom')
HOP = 512 * 4


# Keep file selection local. The dashboard and CLI only supply known IDs.
PRESETS = {
    'grip_dsp': {'hpss-balanced': '均衡', 'hpss-full-texture': '全频纹理',
                 'hpss-rounded': '圆润', 'hpss-sensitive': '灵敏', 'hpss-sharp': '锐利'},
    'trigger_dsp': {'hpss-punch': '均衡冲击', 'hpss-sensitive': '灵敏', 'hpss-vehicle': '载具'},
    'auto_gain': {'responsive': '灵敏', 'default': '标准', 'stable': '平稳'},
}
DEFAULT_PRESETS = {group: next(iter(options)) for group, options in PRESETS.items()}


def validate_presets(values):
    if (type(values) is not dict or values.keys() != PRESETS.keys()
            or any(type(values[k]) is not str or values[k] not in options
                   for k, options in PRESETS.items())):
        raise ValueError('请选择有效的握把、扳机和自动增益预设')
    return dict(values)


def profile_root():
    return Path(os.environ['LOCALAPPDATA'])/'Flydigi-XHaptics'/'dsp_profiles'


def inventory():
    root = profile_root()
    return {group: [dict(id=key, label=label, available=(root/group/(key+'.json')).is_file())
                    for key, label in options.items()] for group, options in PRESETS.items()}


def profile_paths(presets=None):
    picks = validate_presets(DEFAULT_PRESETS if presets is None else presets)
    root = profile_root()
    return tuple(root/group/(picks[group]+'.json') for group in PRESETS)


class Renderer:
    def __init__(self, engine, exe=None, presets=None, voice=None):
        self.voice = voice
        if engine not in ('hpss', 'custom'):
            raise ValueError('无效的 HPSS 模式')
        paths = profile_paths(presets) if engine == 'custom' else ()
        missing = [f'{p.parent.name}/{p.name}' for p in paths if not p.is_file()]
        if missing:
            raise ValueError('缺少本地 HPSS 预设 ' + '、'.join(missing))
        self.jobs = queue.Queue(4)
        self.results = deque(maxlen=4)
        self.partial = bytearray()
        self.epoch = 0
        self.seq = self.last = None
        self.error = None
        self.ready = threading.Event()
        self.running_since = None
        self.process = subprocess.Popen([exe or Path(__file__).with_name('hpss.exe'), *paths],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.thread = threading.Thread(target=self._work, daemon=True)
        try:
            self.thread.start()
            if not self.ready.wait(5) or self.error:
                raise RuntimeError('HPSS 启动失败，请检查渲染器及本地预设')
        except BaseException:
            self.close()
            raise

    def _work(self):
        proc = self.process
        try:
            if proc.stdout.read(4) != b'XH01':
                raise ValueError('无效的 HPSS 响应')
            self.ready.set()
            previous = None
            while True:
                try:
                    item = self.jobs.get(timeout=.25)
                except queue.Empty:
                    if proc.poll() is not None:
                        raise ValueError('HPSS 渲染器意外退出')
                    continue
                if item is None:
                    return
                epoch, stamp, data = item
                if self.epoch != epoch:
                    continue
                self.running_since = time.perf_counter()
                if self.voice and previous != epoch:
                    detector = VoiceDetector(profile=self.voice)
                proc.stdin.write(bytes([previous != epoch]) + data)
                proc.stdin.flush()
                scores = ()
                if self.voice:
                    mono = struct.pack('<512f', *((l + r) / 65536. for l, r in struct.iter_unpack('<hh', data)))
                    scores = detector.feed(mono)
                size = proc.stdout.read(1)
                if size not in (b'\x0a', b'\x0b'):
                    raise ValueError('HPSS 渲染中断')
                raw = proc.stdout.read(size[0]*16)
                if len(raw) != size[0]*16:
                    raise ValueError('HPSS 响应不完整')
                samples = list(struct.iter_unpack('<ffff', raw))
                if not all(math.isfinite(v) and abs(v) <= 1 for row in samples for v in row):
                    raise ValueError('HPSS 输出异常')
                self.results.append((epoch, stamp, samples, scores))
                self.running_since = None
                previous = epoch
        except (OSError, ValueError) as exc:
            self.error = str(exc)
            self.ready.set()

    def reset(self):
        self.epoch += 1
        self.partial.clear()
        self.results.clear()
        self.last = None

    def push(self, raw, pid, player, now):
        if len(raw) < HEADER.size:
            return False
        magic, version, slot, count, sender, seq, stamp = HEADER.unpack_from(raw)
        delta = 1 if self.seq is None else (seq-self.seq) % 2**32
        if ((magic, version, slot, sender) != (b'XH48', 1, player, pid)
                or not 1 <= count <= 512 or len(raw) != HEADER.size + count*4
                or not 0 <= now-stamp <= MAX_AGE_NS or not 0 < delta < 2**31
                or (self.last is not None and stamp < self.last)):
            return False
        if delta != 1 or (self.last is not None and stamp-self.last > MAX_AGE_NS):
            self.reset()
        self.last, self.seq = stamp, seq
        self.partial.extend(raw[HEADER.size:])
        if len(self.partial) >= HOP:
            try:
                self.jobs.put_nowait((self.epoch, stamp, bytes(self.partial[:HOP])))
            except queue.Full:
                self.reset()
                return False
            del self.partial[:HOP]
        return True

    def drain(self, feed, now):
        started = self.running_since
        if self.error or not self.thread.is_alive() or (started and time.perf_counter()-started > 1):
            raise RuntimeError('HPSS 渲染器失去响应，已停止输出')
        while self.results:
            epoch, stamp, samples, scores = self.results.popleft()
            if epoch == self.epoch and 0 <= now-stamp <= MAX_AGE_NS:
                for score in scores:
                    feed.voice_gate.apply(score, stamp / 1e9)
                feed.enqueue(samples, stamp, now)

    def close(self):
        self.reset()
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        if self.thread.ident is not None:
            while self.thread.is_alive():
                try:
                    self.jobs.put(None, timeout=.1)
                    break
                except queue.Full:
                    continue
            self.thread.join()
        self.process.stdin.close()
        self.process.stdout.close()
