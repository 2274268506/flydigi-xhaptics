# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in grip envelope shaper: head transient, lockout, body hold, release.

Design follows the head/lockout/body/release shape described in the MIT-licensed
flydigi-xhaptics-bridge project (trig_rattle.py). Only the envelope idea is
reused; no code or protocol constants are copied.

Per tick (8 samples at 1 kHz):
- head: on a rising edge above ``threshold`` (outside the lockout window) the gain
  starts at 10**(head_db/20) and decays linearly to 1.0 over ``head_ms``.
- lockout: after a head fires, no new head for ``lockout_ms``.
- body: while the envelope stays above threshold, the signal passes at its gain.
- release: after the envelope has been below threshold for ``release_ms``, output
  is zero (no residue).

Default head_db=0 and no other change leaves the signal unchanged. Output is
clamped to the runtime sample cap.
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from safety_limits import SAMPLE_CAP  # noqa: E402

TICK_MS = 8.0


def _check(name, value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not low <= value <= high:
        raise ValueError('%s must be finite and within %s..%s' % (name, low, high))
    return float(value)


class GripEnvelopeShaper:
    def __init__(self, head_db=0.0, head_ms=30.0, lockout_ms=70.0, threshold=0.004, release_ms=150.0):
        self.head_db = _check('head_db', head_db, 0.0, 12.0)
        self.head_ms = _check('head_ms', head_ms, 0.0, 200.0)
        self.lockout_ms = _check('lockout_ms', lockout_ms, 0.0, 1000.0)
        self.threshold = _check('threshold', threshold, 0.0, SAMPLE_CAP)
        self.release_ms = _check('release_ms', release_ms, 0.0, 1000.0)
        self.head_gain = 10.0 ** (self.head_db / 20.0)
        self.active = self.head_db > 0.0
        self.now_ms = 0.0
        self.head_started_ms = None
        self.lockout_until_ms = 0.0
        self.above = False
        self.silent_since_ms = None
        self.heads = 0

    def _head_factor(self):
        if self.head_started_ms is None or self.head_ms <= 0:
            return 1.0
        age = self.now_ms - self.head_started_ms
        if age >= self.head_ms:
            self.head_started_ms = None
            return 1.0
        return 1.0 + (self.head_gain - 1.0) * (1.0 - age / self.head_ms)

    def process(self, pairs):
        """Shape one 8-sample tick. Returns a new list of (left, right) pairs."""
        peak = max(max(abs(l), abs(r)) for l, r in pairs)
        above = peak > self.threshold
        if not self.active:
            self.now_ms += TICK_MS
            return list(pairs)
        if above and not self.above and self.now_ms >= self.lockout_until_ms:
            self.head_started_ms = self.now_ms
            self.lockout_until_ms = self.now_ms + self.lockout_ms
            self.heads += 1
        self.above = above
        if above:
            self.silent_since_ms = None
            gain = self._head_factor()
        else:
            if self.silent_since_ms is None:
                self.silent_since_ms = self.now_ms
            if self.now_ms - self.silent_since_ms >= self.release_ms:
                self.now_ms += TICK_MS
                return [(0.0, 0.0)] * len(pairs)
            gain = self._head_factor()
        self.now_ms += TICK_MS
        return [(max(-SAMPLE_CAP, min(SAMPLE_CAP, l * gain)), max(-SAMPLE_CAP, min(SAMPLE_CAP, r * gain)))
                for l, r in pairs]
