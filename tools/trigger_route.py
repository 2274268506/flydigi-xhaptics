#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Trigger-column routing and 0x57 admission for the Apex 6 haptics frame.

The realtime frame carries one trigger column, so two independent trigger
motors cannot both receive fresh samples in the same report. ``both`` sends the
louder channel to both triggers; ``stereo`` alternates left/right per report
(the reference ApexSenseBridge does the same when the two effects differ).
This module is pure and offline-testable; it does not open any device.
"""
import math
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT / 'reference/openflydigi') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'reference/openflydigi'))
from flydigi import gpa6

MUTE = 3
LEFT = 0
RIGHT = 1
BOTH = 2
from safety_limits import SAMPLE_CAP, WIRE_CEILING


class TriggerRouter:
    """Per-report route selection with the reference alternation state."""

    def __init__(self):
        self.route_right_next = False
        self.counts = {'left': 0, 'right': 0, 'both': 0, 'mute': 0}

    def _count(self, route):
        self.counts[('left', 'right', 'both', 'mute')[route]] += 1

    def select(self, pairs, mode='both', sample_cap=SAMPLE_CAP):
        """Return ``(route, eight trigger samples, active)`` for one report.

        ``pairs`` are eight already-scaled ``(left, right)`` grip-style pairs
        produced by the trigger DSP. The sample cap is re-enforced here.
        """
        if len(pairs) != 8:
            raise ValueError('trigger router expects exactly eight pairs')
        if mode not in ('both', 'auto', 'stereo', 'left', 'right'):
            raise ValueError('unknown trigger route mode')
        if not math.isfinite(sample_cap) or not 0 < sample_cap <= SAMPLE_CAP:
            raise ValueError('trigger sample cap must be within (0, SAMPLE_CAP]')
        left = [left for left, _ in pairs]
        right = [right for _, right in pairs]
        for value in left + right:
            if not math.isfinite(value):
                raise ValueError('nonfinite trigger sample')
        left_active = any(value != 0 for value in left)
        right_active = any(value != 0 for value in right)

        def capped(values):
            return [max(-sample_cap, min(sample_cap, value)) for value in values]

        if not left_active and not right_active:
            self._count(MUTE)
            return MUTE, [0.0] * 8, False

        if mode == 'auto':
            # Reference behavior: share one route when identical, otherwise
            # send the side with the larger quantized peak (right wins ties).
            if left_active and right_active and left == right:
                self._count(BOTH)
                return BOTH, capped(left), True
            left_peak = max((abs(value) for value in left), default=0.0)
            right_peak = max((abs(value) for value in right), default=0.0)
            if right_peak >= left_peak:
                self._count(RIGHT)
                return RIGHT, capped(right), True
            self._count(LEFT)
            return LEFT, capped(left), True

        if mode == 'both':
            left_peak = max((abs(value) for value in left), default=0.0)
            right_peak = max((abs(value) for value in right), default=0.0)
            selected = left if left_peak >= right_peak else right
            self._count(BOTH)
            return BOTH, capped(selected), True

        if mode == 'left':
            selected = left if left_active else right
            self._count(LEFT)
            return LEFT, capped(selected), True

        if mode == 'right':
            selected = right if right_active else left
            self._count(RIGHT)
            return RIGHT, capped(selected), True

        # stereo: identical blocks share one route; otherwise alternate.
        if left_active and right_active and left == right:
            self._count(BOTH)
            return BOTH, capped(left), True
        choose_right = right_active and (not left_active or self.route_right_next)
        self.route_right_next = not self.route_right_next
        if choose_right:
            self._count(RIGHT)
            return RIGHT, capped(right), True
        self._count(LEFT)
        return LEFT, capped(left), True

    def stats(self):
        return dict(self.counts)


def encode(grip_pairs, route, trigger_samples):
    """Build the bare 32-byte 0x57 protocol frame (no HID report id).

    The transport wraps this with the report id; returning a pre-wrapped buffer
    would make ``ReportLayout.wrap`` reject the 33-byte input.
    """
    if len(grip_pairs) != 8 or len(trigger_samples) != 8:
        raise ValueError('encoder expects eight grip and trigger samples')
    left = [left for left, _ in grip_pairs]
    right = [right for _, right in grip_pairs]
    enabled = (route != MUTE, True, True)
    return gpa6.waveform(trigger_samples, left, right, enabled=enabled, selector=route)


def max_offset(cap):
    """Largest encoded byte offset from neutral that a sample clamped to +/-cap can produce.

    gpa6.quantize is floor((x + 1) * 127.5 + 0.5): the positive peak gives floor(cap * 127.5) and
    the negative peak gives ceil(cap * 127.5). Using round() under-admits a full-scale negative
    peak whenever the fractional part is below one half (cap 0.3: 38.25 -> 38 but -0.3 encodes -39).
    """
    return math.ceil(cap * 127.5 - 1e-9)


def frame_allowed(report, grip_cap=SAMPLE_CAP, trigger_cap=SAMPLE_CAP):
    """Strict structural admission matching the reference Apex6 encoder.

    Grip and trigger columns have independent caps so a deliberately
    user-authorized trigger probe cannot raise the grip ceiling.
    """
    for cap in (grip_cap, trigger_cap):
        if not math.isfinite(cap) or not 0 < cap <= WIRE_CEILING:
            raise ValueError('column cap must be finite and within (0, %s]' % WIRE_CEILING)
    if len(report) != 33 or report[0] != 0:
        return False
    f = report[1:]
    if f[:3] != b'\x5a\xa5\x57' or f[3] != 0x1b:
        return False
    if f[29:31] != b'\0\0' or f[31] != sum(f[2:31]) & 255:
        return False
    control = f[4]
    if control & 0x60 or not control & 0x80:
        return False
    if not control & 0x08 or not control & 0x10:
        return False
    route = control & 0x03
    trigger_enabled = bool(control & 0x04)
    grip_delta = max_offset(grip_cap)
    trigger_delta = max_offset(trigger_cap)
    samples = [(f[i], f[i + 1], f[i + 2]) for i in range(5, 29, 3)]
    if any(abs(left - 128) > grip_delta or abs(right - 128) > grip_delta for _, left, right in samples):
        return False
    if trigger_enabled:
        if route not in (LEFT, RIGHT, BOTH):
            return False
        if any(abs(trigger - 128) > trigger_delta for trigger, _, _ in samples):
            return False
    else:
        if route != MUTE:
            return False
        if any(trigger != 128 for trigger, _, _ in samples):
            return False
    return True
