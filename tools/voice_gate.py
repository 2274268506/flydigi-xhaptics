#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Voice-score suppression gate using extracted voice_vad preset parameters.

A voice detector (not provided here) publishes pVoice in 0..1. This module maps
it to a grip/trigger gain with linear interpolation and confirm/hold hysteresis.
The balanced preset defaults: start 0.35, full 0.6, min gain 0.15, confirm 2
windows, hold 1 window. Runtime equivalence to the official engine is unverified.
Pure and offline-testable.
"""
import json
import math
import time

MAX_LINE_BYTES = 4096


def gate_for_profile(profile='balanced', fd=None):
    if profile == 'balanced':
        return VoiceGate(fd=fd)
    if profile == 'moderate':
        return VoiceGate(fd=fd, p_voice_start=.45, p_voice_full=.8,
                         min_gain=.25, confirm_windows=3, hold_windows=3)
    if profile == 'strong':
        return VoiceGate(fd=fd, p_voice_start=.25, p_voice_full=.5,
                         min_gain=.03, confirm_windows=2, hold_windows=10)
    raise ValueError('voice profile must be balanced, moderate or strong')


def voice_gain(p_voice, p_voice_start=0.35, p_voice_full=0.6, min_gain=0.15):
    """Map a voice probability to a suppression gain (1 = untouched)."""
    if not math.isfinite(p_voice) or not 0 <= p_voice <= 1:
        raise ValueError('p_voice must be finite and within 0..1')
    if not math.isfinite(p_voice_start) or not math.isfinite(p_voice_full) or not 0 <= p_voice_start <= p_voice_full <= 1:
        raise ValueError('start/full must satisfy 0 <= start <= full <= 1')
    if not math.isfinite(min_gain) or not 0 <= min_gain <= 1:
        raise ValueError('min_gain must be finite and within 0..1')
    if p_voice <= p_voice_start:
        return 1.0
    if p_voice >= p_voice_full:
        return min_gain
    fraction = (p_voice - p_voice_start) / (p_voice_full - p_voice_start)
    return 1.0 - fraction * (1.0 - min_gain)


class VoiceGate:
    """Consume JSON-lines pVoice and emit a smoothed gain with hysteresis."""

    def __init__(self, fd=None, p_voice_start=0.35, p_voice_full=0.6, min_gain=0.15,
                 confirm_windows=2, hold_windows=1, stale_seconds=0.25):
        if not isinstance(confirm_windows, int) or confirm_windows < 1:
            raise ValueError('confirm_windows must be a positive integer')
        if not isinstance(hold_windows, int) or hold_windows < 0:
            raise ValueError('hold_windows must be a non-negative integer')
        voice_gain(0.5, p_voice_start, p_voice_full, min_gain)  # validate curve
        if not math.isfinite(stale_seconds) or stale_seconds <= 0:
            raise ValueError('stale_seconds must be finite and positive')
        self.fd = fd
        self.start = p_voice_start
        self.full = p_voice_full
        self.min_gain = min_gain
        self.confirm = confirm_windows
        self.hold = hold_windows
        self.engaged = False
        self.voice_run = 0
        self.quiet_run = 0
        self.last_attenuated = 1.0
        self.current_gain = 1.0
        self.buffer = b''
        self.eof = False
        self.updates = 0
        self.engaged_windows = 0
        self.invalid_lines = 0
        self.stale_seconds = stale_seconds
        self.last_update = None
        self.stale = False
        self.stale_releases = 0
        self.stale_lines = 0
        self.future_lines = 0
        self.feed_end_reason = None
        self.score_max = 0.0
        self.below_start_windows = 0

    def apply(self, p_voice, now=None):
        gain = voice_gain(p_voice, self.start, self.full, self.min_gain)
        now = time.monotonic() if now is None else now
        if not math.isfinite(now) or now < 0:
            raise ValueError('now must be finite and nonnegative')
        if self.eof:
            raise ValueError('Cannot update a disconnected voice gate')
        self.gain_at(now)
        self.last_update = now
        self.stale = False
        self.updates += 1
        self.score_max = max(self.score_max, p_voice)
        self.below_start_windows += p_voice <= self.start
        if gain < 1.0:
            self.voice_run += 1
            self.quiet_run = 0
            self.last_attenuated = gain
            if not self.engaged and self.voice_run >= self.confirm:
                self.engaged = True
        else:
            self.quiet_run += 1
            self.voice_run = 0
            if self.engaged and self.quiet_run > self.hold:
                self.engaged = False
        if self.engaged:
            self.engaged_windows += 1
            self.current_gain = self.last_attenuated if gain == 1.0 else gain
        else:
            self.current_gain = 1.0
        return self.current_gain

    def _release(self):
        self.engaged = False
        self.voice_run = self.quiet_run = 0
        self.last_attenuated = self.current_gain = 1.0

    def gain_at(self, now):
        """A failed/stalled optional detector must not leave attenuation latched."""
        if not math.isfinite(now) or now < 0:
            raise ValueError('now must be finite and nonnegative')
        if self.eof:
            self._release()
        elif self.last_update is not None and now - self.last_update >= self.stale_seconds:
            if not self.stale:
                self.stale_releases += 1
            self.stale = True
            self._release()
        return self.current_gain

    def disconnect(self, reason='eof'):
        self.eof = True
        self.feed_end_reason = reason
        self.buffer = b''
        self._release()

    def feed(self, data, now):
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError('voice feed requires bytes')
        if self.eof:
            raise ValueError('Cannot feed a disconnected voice gate')
        self.gain_at(now)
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
        value = event.get('p_voice', event.get('voice'))
        try:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError('Probability must be a JSON number')
            voice_gain(value, self.start, self.full, self.min_gain)
            updated = now
            if 'monotonic_ns' in event:
                stamp = event['monotonic_ns']
                if isinstance(stamp, bool) or not isinstance(stamp, int) or stamp < 0:
                    raise ValueError('Invalid producer timestamp')
                updated = stamp / 1e9
                if now - updated >= self.stale_seconds:
                    self.stale_lines += 1
                    return
                if updated - now > 0.05:
                    self.future_lines += 1
                    return
                updated = min(updated, now)  # a read can follow the consumer's tick by a few us
                if self.last_update is not None and updated < self.last_update:
                    self.stale_lines += 1
                    return
            self.apply(value, now=updated)
        except (TypeError, ValueError, OverflowError):
            self.invalid_lines += 1

    def stats(self):
        return {'updates': self.updates, 'engaged_windows': self.engaged_windows,
                'invalid_lines': self.invalid_lines, 'eof': self.eof,
                'engaged': self.engaged, 'current_gain': round(self.current_gain, 4),
                'curve': {'p_voice_start': self.start, 'p_voice_full': self.full, 'min_gain': self.min_gain},
                'score_max': self.score_max, 'below_start_windows': self.below_start_windows,
                'confirm_windows': self.confirm, 'hold_windows': self.hold,
                'stale_seconds': self.stale_seconds, 'stale': self.stale,
                'stale_releases': self.stale_releases, 'stale_lines': self.stale_lines,
                'future_lines': self.future_lines, 'feed_end_reason': self.feed_end_reason,
                'timestamp_policy': 'producer monotonic_ns checked when present; legacy events use receipt time',
                'policy': 'preset probability curve/hysteresis; detector failure releases attenuation to gain 1'}
