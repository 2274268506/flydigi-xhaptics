# SPDX-License-Identifier: GPL-3.0-or-later
"""Hold and pulse trigger output with a bounded release tail (offline only).

- hold: output follows the curve while travel is past the start handle; on
  release the last level continues for ``release_ms``.
- pulse: one stroke fires once when travel reaches the curve's end handle; the
  level then continues for ``pulse_ms``. It re-arms after the trigger rests.

Tails are capped at 1000 ms. Resting (travel <= rest_pct) clears state. Output is
a 0..1 gain for the trigger path. Nothing here touches a device.
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from trigger_curve import TriggerCurve  # noqa: E402

MODES = ('hold', 'pulse')
TAIL_MAX_MS = 1000.0


def _ms(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not 0 <= value <= TAIL_MAX_MS:
        raise ValueError('%s must be finite and within 0..%d ms' % (name, TAIL_MAX_MS))
    return float(value)


class TriggerMotor:
    def __init__(self, curve, mode='hold', release_ms=150.0, pulse_ms=150.0, rest_pct=0.4):
        if not isinstance(curve, TriggerCurve):
            raise ValueError('curve must be a TriggerCurve')
        if mode not in MODES:
            raise ValueError('mode must be hold or pulse')
        if isinstance(rest_pct, bool) or not isinstance(rest_pct, (int, float)) or not 0 <= rest_pct < 100:
            raise ValueError('rest_pct must be within 0..100')
        self.curve = curve
        self.mode = mode
        self.release_ms = _ms('release_ms', release_ms)
        self.pulse_ms = _ms('pulse_ms', pulse_ms)
        self.rest_pct = float(rest_pct)
        self.start_pct = curve.points[0][0]
        self.end_pct = curve.points[2][0]
        self.active_level = 0.0
        self.tail = None            # (until_ms, level)
        self.stroke_done = False

    def _start_tail(self, now_ms, level, duration_ms):
        self.tail = (now_ms + duration_ms, level) if duration_ms > 0 and level > 0 else None

    def step(self, now_ms, travel_pct):
        """Return the output gain (0..1) for one sample."""
        if isinstance(travel_pct, bool) or not isinstance(travel_pct, (int, float)) or not math.isfinite(travel_pct) \
                or not 0 <= travel_pct <= 100:
            raise ValueError('travel_pct must be finite and within 0..100')
        resting = travel_pct <= self.rest_pct
        if resting:
            self.stroke_done = False
        duration = self.release_ms if self.mode == 'hold' else self.pulse_ms
        if resting or travel_pct < self.start_pct or self.stroke_done:
            if self.active_level > 0:
                self._start_tail(now_ms, self.active_level, duration)
            self.active_level = 0.0
            if self.tail is not None and now_ms < self.tail[0]:
                return self.tail[1] / 100.0
            self.tail = None
            return 0.0
        self.tail = None
        level = self.curve.strength_at(travel_pct)
        if self.mode == 'pulse':
            if travel_pct < self.end_pct:
                return 0.0                       # pulse is silent until the end handle
            self.stroke_done = True
            self.active_level = 0.0
            self._start_tail(now_ms, level, duration)
            return level / 100.0
        self.active_level = level
        return level / 100.0
