#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Quantization and dynamic-range statistics for the 0x57 motor frame.

At the historical 0.06 sample cap, ``gpa6.quantize`` provided about 16 encoded
levels (byte delta -8..+7). The runtime cap is now 0.30, so the available level
range is wider. A single output peak still cannot reveal whether the signal was
clipped, how much of that range was used, or how often samples quantized back to
neutral. These counters make those observable from the encoded frame and from
post-mix float samples.

Pure and offline-testable; it does not open any device. Clipping (pre-clamp
magnitude reaching the cap) is counted separately in the motor queue, where the
scaled value still exists before clamping.
"""
import math
from safety_limits import SAMPLE_CAP

NEUTRAL = 128
# Historical 0.06 cap mapping in gpa6.quantize: positive peak -> +7, negative peak -> -8.
CAP_POSITIVE_DELTA = 7
CAP_NEGATIVE_DELTA = -8


def quantized_delta(sample):
    """Encoded byte delta (0..255 minus 128) for a float sample.

    Mirrors ``gpa6.quantize`` (floor((x + 1) * 127.5 + 0.5) clamped to 0..255)
    without importing the backend, so this module stays dependency-free.
    """
    if not math.isfinite(sample):
        raise ValueError('sample must be finite')
    x = max(-1.0, min(1.0, sample))
    return max(0, min(255, math.floor((x + 1.0) * 127.5 + 0.5))) - NEUTRAL


class Column:
    def __init__(self):
        self.float_samples = 0
        self.peak = 0.0
        self.sum_sq = 0.0
        self.encoded = 0
        self.quantized_zero = 0
        self.at_cap = 0
        self.levels = set()
        self.min_delta = None
        self.max_delta = None

    def add_float(self, value, cap=SAMPLE_CAP):
        """One post-mix float sample (already clamped), for RMS/peak/crest."""
        if not math.isfinite(value):
            value = 0.0
        self.peak = max(self.peak, abs(value))
        if abs(value) >= cap - 1e-9:
            self.at_cap += 1
        self.sum_sq += value * value
        self.float_samples += 1

    def add_encoded(self, byte_value):
        """One encoded byte from the frame, for neutral/level-usage counts."""
        delta = byte_value - NEUTRAL
        self.encoded += 1
        if delta == 0:
            self.quantized_zero += 1
        self.levels.add(delta)
        self.min_delta = delta if self.min_delta is None else min(self.min_delta, delta)
        self.max_delta = delta if self.max_delta is None else max(self.max_delta, delta)

    def stats(self):
        rms = math.sqrt(self.sum_sq / self.float_samples) if self.float_samples else 0.0
        crest = 20 * math.log10(self.peak / rms) if (self.float_samples and rms > 0) else 0.0
        return {
            'float_samples': self.float_samples,
            'encoded_samples': self.encoded,
            'peak': round(self.peak, 6),
            'rms': round(rms, 6),
            'crest_factor_db': round(crest, 3),
            'at_cap': self.at_cap,
            'at_cap_ratio': round(self.at_cap / self.float_samples, 6) if self.float_samples else None,
            'quantized_zero': self.quantized_zero,
            'quantized_zero_ratio': round(self.quantized_zero / self.encoded, 6) if self.encoded else None,
            'levels_used': len(self.levels),
            'min_delta': self.min_delta,
            'max_delta': self.max_delta,
        }


class DynamicsStats:
    """Accumulates per-column quantization and dynamic-range statistics."""

    def __init__(self, sample_cap=SAMPLE_CAP):
        if isinstance(sample_cap, bool) or not isinstance(sample_cap, (int, float)) \
                or not math.isfinite(sample_cap) or sample_cap <= 0:
            raise ValueError('sample cap must be finite and positive')
        self.sample_cap = float(sample_cap)
        self.grip = Column()
        self.trigger = Column()

    def add_grip_float(self, left, right):
        self.grip.add_float(left, self.sample_cap)
        self.grip.add_float(right, self.sample_cap)

    def add_trigger_float(self, value):
        self.trigger.add_float(value, self.sample_cap)

    def add_frame(self, frame, trigger_enabled):
        """Parse one bare 32-byte 0x57 frame into per-column encoded samples.

        The 24 sample bytes are ordered (trigger, left, right) x 8 starting at
        offset 5; offsets 0..3 are the 5a a5 57 1b header, offset 4 the control
        byte, and offsets 29..31 the trailing zeroes and checksum.
        """
        if len(frame) != 32 or frame[:4] != b'\x5a\xa5\x57\x1b':
            raise ValueError('dynamics expects a bare 32-byte 0x57 frame')
        for i in range(8):
            trigger_byte = frame[5 + i * 3]
            left_byte = frame[6 + i * 3]
            right_byte = frame[7 + i * 3]
            self.grip.add_encoded(left_byte)
            self.grip.add_encoded(right_byte)
            if trigger_enabled:
                self.trigger.add_encoded(trigger_byte)

    def stats(self):
        return {'grip': self.grip.stats(), 'trigger': self.trigger.stats()}
