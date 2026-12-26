# SPDX-License-Identifier: GPL-3.0-or-later
"""One local message-mode pipe, bound to a single Moonlight child."""
import ctypes as ct
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID
from functools import cache
import os
import secrets
import struct
import time

from pcm_live_consumer import PcmLiveConsumer
from win_dsp import DspFeed


@cache
def function(name, result, *args):
    fn = getattr(ct.WinDLL('kernel32', use_last_error=True), name)
    fn.restype, fn.argtypes = result, args
    return fn


class TriggerPressure:
    packet = struct.Struct('<4sBBBBIQ')
    max_age_ns = 150_000_000

    def __init__(self):
        self.clear()

    def clear(self):
        self.stamp = 0
        self.values = (0, 0)
        self.rejection = None

    def update(self, raw, pid, player, now):
        if len(raw) != self.packet.size:
            self.rejection = 'pressure_size'
            return False
        magic, version, slot, left, right, sender, stamp = self.packet.unpack(raw)
        if (magic, version, slot, sender) != (b'XHTP', 1, player, pid):
            self.rejection = 'pressure_header'
            return False
        if stamp <= self.stamp:
            self.rejection = 'pressure_sequence'
            return False
        if not 0 <= now - stamp <= self.max_age_ns:
            self.rejection = 'pressure_future' if stamp > now else 'pressure_stale'
            return False
        self.rejection = None
        self.stamp, self.values = stamp, (left, right)
        return True

    def fresh(self):
        return self.stamp > 0 and 0 <= time.perf_counter_ns() - self.stamp <= self.max_age_ns

    def poll(self):
        if not self.fresh():
            return (0, 0)
        return self.values


class PipeConsumer(PcmLiveConsumer):
    boundary_packet = struct.Struct('<4sBBBBII')
    renderer = None
    stream_serial = None
    stream_active = None  # Earlier clients have no lifecycle notifications.

    pad_packet = struct.Struct('<4sBBHiIQ')
    pad_instance = None
    pad_stamp = 0
    pad_epoch = 0

    def _pad_state(self, raw, now):
        if len(raw) != self.pad_packet.size:
            self._reject('invalid_pad')
            return False
        magic, version, player, reserved, instance, pid, stamp = self.pad_packet.unpack(raw)
        if ((magic, version, player, reserved, pid) != (b'XHPD', 1, self.player, 0, self.child.pid)
                or instance < -1 or stamp <= self.pad_stamp or not 0 <= now-stamp <= 500_000_000):
            self._reject('invalid_pad')
            return False
        self.pad_stamp = stamp
        if instance == self.pad_instance:
            return False
        self.pad_instance = instance
        self.pad_epoch += 1
        self._reset_feedback()
        return True

    def _boundary(self, raw):
        if len(raw) != self.boundary_packet.size:
            self._reject('invalid_boundary')
            return False
        magic, version, player, active, reserved, pid, serial = self.boundary_packet.unpack(raw)
        if ((magic, version, player, reserved, pid) != (b'XHST', 1, self.player, 0, self.child.pid)
                or active > 1 or (self.stream_serial is not None and
                                  not 0 < (serial-self.stream_serial) % 2**32 < 2**31)):
            self._reject('invalid_boundary')
            return False
        self.stream_serial, self.stream_active = serial, bool(active)
        self.pad_instance = None
        self._reset_feedback()
        return True

    def _reset_feedback(self):
        if self.renderer:
            self.renderer.reset()
        if self.pressure:
            self.pressure.clear()
        self._clear_fallback()
        self.rumble = None
        self.sources.current = 'waiting'
        self.sources.last_pcm_ns = None
        self.pcm_seen = False

    def __init__(self, gain, triggers=False, dsp=None, mix="off", *, options=None):
        options = options or {}
        self.pressure = TriggerPressure() if triggers else None
        self.player, self.direct = 0, True
        self._init_mapping(gain, options.get('shaping', 'hard'), options.get('fallback', True))
        self.dsp = DspFeed(gain, dsp, mix, options=options) if dsp else None
        if self.dsp:
            self.feed = self.dsp
        self.feed.max_ready = 48
        self.path = r'\\.\pipe\xhaptics-' + secrets.token_hex(16)
        self.connected = False
        self.child = None
        self.buffer = ct.create_string_buffer(4096)
        self.connect = function('ConnectNamedPipe', BOOL, HANDLE, LPVOID)
        self.peer = function('GetNamedPipeClientProcessId', BOOL, HANDLE, ct.POINTER(DWORD))
        self.read = function('ReadFile', BOOL, HANDLE, LPVOID, DWORD, ct.POINTER(DWORD), LPVOID)
        self.release = function('CloseHandle', BOOL, HANDLE)
        create = function('CreateNamedPipeW', HANDLE, LPCWSTR, DWORD, DWORD, DWORD, DWORD, DWORD, DWORD, LPVOID)
        # INBOUND | FIRST_PIPE_INSTANCE, MESSAGE | READMODE_MESSAGE | NOWAIT | REJECT_REMOTE_CLIENTS
        self.handle = create(self.path, 0x80001, 0xF, 1, 0, 65536, 0, None)
        if self.handle == HANDLE(-1).value:
            raise ct.WinError(ct.get_last_error())

    def environment(self):
        return dict(os.environ, XHAPTICS_TRIGGER_PRESSURE='1' if self.pressure else '0',
                    XHAPTICS_FEEDBACK_SOCKET=self.path, XHAPTICS_PIPE_SERVER=str(os.getpid()),
                    XHAPTICS_FEEDBACK_OBSERVE_ONLY='1', XHAPTICS_FEEDBACK_PLAYER='0',
                    XHAPTICS_HPSS='1' if self.renderer else '0',
                    XHAPTICS_AUDIO_DSP='1' if self.dsp else '0',
                    XHAPTICS_FEEDBACK_PCM_OBSERVE='0' if self.dsp else '1',
                    XHAPTICS_FEEDBACK_PCM_CONTINUOUS='0' if self.dsp else '1')

    def receive(self):
        if not self.connected:
            if not self.connect(self.handle, None):
                error = ct.get_last_error()
                if error == 536:  # ERROR_PIPE_LISTENING
                    return None
                if error != 535:  # ERROR_PIPE_CONNECTED
                    raise ct.WinError(error)
            pid = DWORD()
            if not self.peer(self.handle, ct.byref(pid)) or pid.value != self.child.pid:
                raise PermissionError('Moonlight pipe PID mismatch')
            self.connected = True
        size = DWORD()
        if not self.read(self.handle, self.buffer, len(self.buffer), ct.byref(size), None):
            error = ct.get_last_error()
            if error == 232:  # ERROR_NO_DATA
                return None
            raise ct.WinError(error)
        return self.buffer[:size.value]

    def poll(self, timeout=0, max_datagrams=8):
        # Supervisor idle waits are 10–20 ms. Never slow output ticks (<=8 ms)
        # or the 5 ms prefill loop. Keep draining when traffic is present.
        if timeout >= .010:
            idle = not self.connected or self.stream_active is False or self.pad_instance == -1
            return self._poll(time.perf_counter() + timeout, max_datagrams, 0., .010 if idle else .004)
        return self._poll(time.perf_counter() + timeout, max_datagrams, 0.)

    # Only active motor ticks use precision waiting. Admission, hotplug and
    # self-test keep ordinary sleeps, with no changes to system timer settings.
    guard = .00055

    def poll_until(self, deadline):
        return self._poll(deadline, 8, 0. if self.source == 'waiting' else self.guard)

    def _poll(self, end, max_datagrams, guard, interval=.001):
        processed = 0
        while processed < max_datagrams:
            raw = self.receive()
            if raw is None:
                remaining = end - time.perf_counter()
                if processed or remaining <= 0:
                    break
                if guard and remaining <= guard:
                    # The scheduler polls once more immediately before mapping.
                    while time.perf_counter() < end:
                        pass
                    break
                time.sleep(min(.002 if guard else interval, remaining - guard))
                continue
            now = time.perf_counter_ns()
            if raw.startswith(b'XHST'):
                processed += 1
                if self._boundary(raw):
                    # Return control before processing the next stream.
                    break
                continue
            if self.stream_active is False:
                processed += 1
                continue
            if raw.startswith(b'XHPD'):
                processed += 1
                if self._pad_state(raw, now):
                    break
                continue
            if self.pad_instance == -1:
                processed += 1
                continue
            if raw.startswith(b'XHTP'):
                if self.pressure and self.pressure.update(raw, self.child.pid, self.player, now):
                    self.stats['pressure_events'] = self.stats.get('pressure_events', 0) + 1
                else:
                    self._reject(self.pressure.rejection if self.pressure else 'pressure_disabled')
            elif self.dsp and not raw.startswith(b'{'):
                if (self.renderer or self.dsp).push(raw, self.child.pid, self.player, now):
                    # A rumble stop later in this batch must not clear fresh audio.
                    self.sources.current = 'dsp'
                    if raw.count(b'\0', 24) != len(raw)-24:
                        self.stats['dsp_signal'] = self.stats.get('dsp_signal', 0) + 1
                    self.stats['dsp_packets'] = self.stats.get('dsp_packets', 0) + 1
                else:
                    self._reject('invalid_dsp')
            else:
                self._handle(raw, now, self.child.pid)
            processed += 1
        now = time.perf_counter_ns()
        if self.dsp:
            if self.renderer:
                self.renderer.drain(self.dsp, now)
            self.sources.current = self.dsp.update(now, self.rumble)
        else:
            self._fill_rumble(now)
        return processed

    def discard_pending(self, limit=256):
        for _ in range(limit):
            raw = self.receive()
            if raw is None:
                self._reset_feedback()
                return
            if raw.startswith(b'XHST'):
                self._boundary(raw)
            elif self.stream_active is not False and raw.startswith(b'XHPD'):
                self._pad_state(raw, time.perf_counter_ns())
        raise RuntimeError('Feedback backlog exceeded admission limit')

    def close(self):
        if self.handle is not None:
            handle, self.handle = self.handle, None
            self.connected = False
            try:
                self.release(handle)
            finally:
                self.feed.close()
                if self.renderer:
                    self.renderer.close()
