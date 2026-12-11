#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded native-rumble fallback/overlay mixer for the live grip owner.

A kernel FF receiver (``rumble-tap``) publishes rumble magnitudes as JSON lines.
When audio grip samples are silent for a side, this module substitutes a
65 Hz (left) / 150 Hz (right) carrier scaled by that side's rumble magnitude.
That precedence is the one used by the reference ApexSenseBridge: audio first,
native rumble only as a fallback when the audio path is quiet.

Overlay adds these synthesized carriers to audio with a separate native gain
and shared hard cap. This is not official Fusion or a reconstruction of the
game's original motor waveform. It consumes events from a bounded feed.
"""
import json
import math
from safety_limits import SAMPLE_CAP
from dsp_mix_policy import validate_policy, AudioActivity

MAX_LINE_BYTES = 4096


def _clamp(value, limit):
    return max(-limit, min(limit, value))


class RumbleState:
    """Latest per-side rumble magnitude (0..255) with a bounded stale timeout."""

    def __init__(self, stale_seconds=0.25):
        if not math.isfinite(stale_seconds) or stale_seconds <= 0:
            raise ValueError('stale timeout must be finite and positive')
        self.stale_seconds = stale_seconds
        self.left = 0
        self.right = 0
        self.updated = None
        self.updates = 0
        self.active_updates = 0
        self.stale_drops = 0

    def update(self, left, right, now):
        if isinstance(left, bool) or isinstance(right, bool):
            raise ValueError('boolean is not a rumble magnitude')
        if not isinstance(left, int) or not isinstance(right, int):
            raise ValueError('rumble magnitudes must be integers')
        if not 0 <= left <= 255 or not 0 <= right <= 255:
            raise ValueError('rumble magnitudes must be within 0..255')
        self.left = left
        self.right = right
        self.updated = now
        self.updates += 1
        if left or right:
            self.active_updates += 1

    def sample(self, now):
        """Return ``(left, right, active)``; stale or zero state is silent."""
        if self.updated is None:
            return 0, 0, False
        if now - self.updated > self.stale_seconds:
            if self.left or self.right:
                self.stale_drops += 1
            self.left = self.right = 0
            self.updated = None
            return 0, 0, False
        return self.left, self.right, bool(self.left or self.right)

    def stats(self):
        return {'updates': self.updates, 'active_updates': self.active_updates,
                'stale_drops': self.stale_drops, 'stale_seconds': self.stale_seconds}


class NativeRumbleFeed:
    """Incremental JSON-lines consumer plus a precedence grip mixer."""

    def __init__(self, fd=None, stale_seconds=0.25, carrier_left=65.0, carrier_right=150.0,
                 sample_rate=1000.0, sample_cap=SAMPLE_CAP, mode='fallback', native_gain=0.5, mix_policy='overlay'):
        for value in (carrier_left, carrier_right, sample_rate, sample_cap):
            if not math.isfinite(value) or value <= 0:
                raise ValueError('carrier/rate/cap must be finite and positive')
        if sample_cap > SAMPLE_CAP:
            raise ValueError('sample cap must not exceed %s' % SAMPLE_CAP)
        if mode not in ('fallback', 'overlay'):
            raise ValueError('unsupported native rumble mode')
        if isinstance(native_gain, bool) or not isinstance(native_gain, (int, float)) or not math.isfinite(native_gain) or not 0 <= native_gain <= 1:
            raise ValueError('native gain must be within 0..1')
        self.mix_policy = validate_policy(mix_policy)
        self.audio_activity = AudioActivity()
        self.source_blocks = [{key: 0 for key in ('audio', 'native', 'mixed', 'silent')} for _ in range(2)]
        self.clipped_samples = [0, 0]
        self.mode, self.native_gain = mode, native_gain
        self.fd = fd
        self.rumble = RumbleState(stale_seconds)
        self.carrier_left = carrier_left
        self.carrier_right = carrier_right
        self.sample_rate = sample_rate
        self.sample_cap = sample_cap
        self.phase_left = 0.0
        self.phase_right = 0.0
        self.buffer = b''
        self.eof = False
        self.invalid_lines = 0
        self.ignored_lines = 0
        self.mixed_reports = 0
        self.pcm_reports = 0
        self.reports = 0
        self.last_native_pairs = [(0.0, 0.0)] * 8
        self.last_carrier_pairs = [(0.0, 0.0)] * 8
        self.pressure = (0, 0)
        self.pressure_updated = None
        self.disconnected = False
        self.stale_lines = 0

    def disconnect(self):
        self.eof = True
        self.disconnected = True
        self.rumble.left = self.rumble.right = 0
        self.rumble.updated = None
        self.pressure_updated = None
        self.pressure = (0, 0)
        self.buffer = b''
        self.last_native_pairs = [(0.0, 0.0)] * 8
        self.last_carrier_pairs = [(0.0, 0.0)] * 8
        self.audio_activity = AudioActivity()

    def pressure_sample(self, now):
        if self.disconnected or self.pressure_updated is None or now - self.pressure_updated > .25:
            raise OSError('native input proxy heartbeat lost')
        return self.pressure

    def feed(self, data, now):
        """Consume bytes; complete lines update state, malformed lines are counted."""
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError('rumble feed requires bytes')
        if self.disconnected:
            return
        self.buffer += bytes(data)
        while True:
            newline = self.buffer.find(b'\n')
            if newline < 0:
                if len(self.buffer) > MAX_LINE_BYTES:
                    self.buffer = b''
                    self.invalid_lines += 1
                return
            line, self.buffer = self.buffer[:newline], self.buffer[newline + 1:]
            if len(line) > MAX_LINE_BYTES:
                self.invalid_lines += 1
                continue
            self._consume_line(line, now)

    def _consume_line(self, line, now):
        line = line.strip()
        if not line:
            return
        try:
            event = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            self.invalid_lines += 1
            return
        if not isinstance(event, dict):
            self.invalid_lines += 1
            return
        if event.get('event', 'virtual_rumble') != 'virtual_rumble':
            self.ignored_lines += 1
            return
        timestamp = event.get('monotonic_ns')
        if timestamp is not None:
            if (isinstance(timestamp, bool) or not isinstance(timestamp, int)
                    or not 0 <= now - timestamp / 1e9 <= self.rumble.stale_seconds):
                self.stale_lines += 1
                return
        left = event.get('left', 0)
        right = event.get('right', 0)
        try:
            self.rumble.update(left, right, now)
            pressure = (event.get('left_pressure', 0), event.get('right_pressure', 0))
            if all(type(value) is int and 0 <= value <= 255 for value in pressure):
                self.pressure, self.pressure_updated = pressure, now
        except ValueError:
            self.invalid_lines += 1

    def mix(self, pcm_pairs, now):
        """Apply selected fallback/overlay policy to eight left/right PCM pairs."""
        if len(pcm_pairs) != 8:
            raise ValueError('mixer expects exactly eight PCM pairs')
        # Validate the whole block before mutating phase, hysteresis or telemetry.
        for pair in pcm_pairs:
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                raise ValueError('mixer expects stereo PCM pairs')
            for value in pair:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise ValueError('nonfinite or invalid PCM pair reached the mixer')
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
            raise ValueError('mixer time must be finite')
        rumble_left, rumble_right, rumble_active = self.rumble.sample(now)
        left_audio = any(left != 0 for left, _ in pcm_pairs)
        right_audio = any(right != 0 for _, right in pcm_pairs)
        if self.mode == 'overlay' and self.mix_policy == 'audio_first':
            left_audio, right_audio = self.audio_activity.update(pcm_pairs)
        if self.mode == 'overlay':
            for side, (audio, native) in enumerate(((left_audio, rumble_active and rumble_left),
                                                    (right_audio, rumble_active and rumble_right))):
                if self.mix_policy == 'audio_first' and audio:
                    native = False
                elif self.mix_policy == 'native_first' and native:
                    audio = False
                key = 'mixed' if audio and native else 'audio' if audio else 'native' if native else 'silent'
                self.source_blocks[side][key] += 1
        mixed_used = False
        output = []
        self.last_native_pairs = []
        self.last_carrier_pairs = []
        step_left = 2.0 * math.pi * self.carrier_left / self.sample_rate
        step_right = 2.0 * math.pi * self.carrier_right / self.sample_rate
        for left, right in pcm_pairs:
            carrier_left = carrier_right = 0.0
            native_left = native_right = 0.0
            if self.mode == 'overlay':
                carrier_left = math.sin(self.phase_left) * self.sample_cap * (rumble_left / 255.0)
                carrier_right = math.sin(self.phase_right) * self.sample_cap * (rumble_right / 255.0)
                if self.mix_policy == 'audio_first':
                    if left_audio: carrier_left = 0.0
                    if right_audio: carrier_right = 0.0
                elif self.mix_policy == 'native_first':
                    if rumble_active and rumble_left: left = 0.0
                    if rumble_active and rumble_right: right = 0.0
                native_left = carrier_left * self.native_gain
                native_right = carrier_right * self.native_gain
                self.clipped_samples[0] += abs(left + native_left) > self.sample_cap
                self.clipped_samples[1] += abs(right + native_right) > self.sample_cap
                out_left = _clamp(left + native_left, self.sample_cap)
                out_right = _clamp(right + native_right, self.sample_cap)
                mixed_used = mixed_used or bool(native_left or native_right)
            elif left_audio:
                out_left = _clamp(left, self.sample_cap)
            elif rumble_active and rumble_left:
                out_left = _clamp(math.sin(self.phase_left) * self.sample_cap * (rumble_left / 255.0),
                                  self.sample_cap)
                mixed_used = True
            else:
                out_left = 0.0
            if self.mode == 'overlay':
                pass
            elif right_audio:
                out_right = _clamp(right, self.sample_cap)
            elif rumble_active and rumble_right:
                out_right = _clamp(math.sin(self.phase_right) * self.sample_cap * (rumble_right / 255.0),
                                   self.sample_cap)
                mixed_used = True
            else:
                out_right = 0.0
            self.last_carrier_pairs.append((carrier_left, carrier_right))
            self.last_native_pairs.append((native_left, native_right))
            output.append((out_left, out_right))
            self.phase_left = (self.phase_left + step_left) % (2.0 * math.pi)
            self.phase_right = (self.phase_right + step_right) % (2.0 * math.pi)
        self.reports += 1
        if mixed_used:
            self.mixed_reports += 1
        if left_audio or right_audio:
            self.pcm_reports += 1
        return output

    def stats(self):
        return {'source_blocks': [dict(side) for side in self.source_blocks],
                'clipped_samples': list(self.clipped_samples),
                'mix_policy': self.mix_policy, 'reports': self.reports, 'pcm_reports': self.pcm_reports,
                'native_fallback_reports': self.mixed_reports if self.mode == 'fallback' else 0,
                'invalid_lines': self.invalid_lines, 'ignored_lines': self.ignored_lines,
                'eof': self.eof, 'carrier_hz': [self.carrier_left, self.carrier_right],
                'sample_cap': self.sample_cap, 'rumble': self.rumble.stats(),
                'mode': self.mode, 'native_gain': self.native_gain, 'stale_lines': self.stale_lines,
                'native_overlay_reports': self.mixed_reports if self.mode == 'overlay' else 0,
                'policy': 'audio + synthesized native carrier, hard cap; not official Fusion' if self.mode == 'overlay'
                          else 'audio precedence; native rumble carrier fallback; not Fusion'}
