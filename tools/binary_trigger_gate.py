# SPDX-License-Identifier: GPL-3.0-or-later
"""Binary press gate for the trigger path (offline only, not wired into live_grip).

Assumes the micro-switch trigger reports only 0 and 255 (see the 2026-12-08
evidence: three runs were strictly binary). A sample is pressed when travel is at
or above ``press_threshold``. A state change is accepted only after the new state
has held for ``debounce_ms``. On release the gain decays exponentially from 1.0
to 0 over ``release_ms`` so the trigger tail fades instead of cutting off.

The gain is 0..1 and is meant to multiply the trigger PCM. Nothing here touches
a device.
"""
import math

RELEASE_FLOOR = 1e-3   # decay reaches this fraction at release_ms, then output is 0
TRAVEL_MAX = 255


def _nonneg_ms(name, value, upper):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not 0 <= value <= upper:
        raise ValueError('%s must be finite and within 0..%s ms' % (name, upper))
    return float(value)


class BinaryTriggerGate:
    def __init__(self, press_threshold=128, debounce_ms=10.0, release_ms=150.0):
        if isinstance(press_threshold, bool) or not isinstance(press_threshold, int) \
                or not 0 <= press_threshold <= TRAVEL_MAX:
            raise ValueError('press_threshold must be an integer within 0..%d' % TRAVEL_MAX)
        self.press_threshold = press_threshold
        self.debounce_ms = _nonneg_ms('debounce_ms', debounce_ms, 1000.0)
        self.release_ms = _nonneg_ms('release_ms', release_ms, 1000.0)
        self.pressed = False
        self._candidate = False
        self._candidate_since = None
        self._release_at = None      # time the release was accepted (ms)
        # decay constant so that exp(-release_ms / tau) == RELEASE_FLOOR
        self._tau = self.release_ms / -math.log(RELEASE_FLOOR) if self.release_ms > 0 else 0.0

    def step(self, now_ms, travel):
        """Return the 0..1 gain for one sample of raw travel (0..255)."""
        if isinstance(travel, bool) or not isinstance(travel, int) or not 0 <= travel <= TRAVEL_MAX:
            raise ValueError('travel must be an integer within 0..%d' % TRAVEL_MAX)
        if isinstance(now_ms, bool) or not isinstance(now_ms, (int, float)) or not math.isfinite(now_ms):
            raise ValueError('now_ms must be finite')
        raw = travel >= self.press_threshold

        if raw != self.pressed:
            if raw != self._candidate or self._candidate_since is None:
                self._candidate = raw
                self._candidate_since = now_ms
            if now_ms - self._candidate_since >= self.debounce_ms:
                self.pressed = raw
                self._candidate_since = None
                if raw:
                    self._release_at = None
                else:
                    # the tail starts at full level when the release is accepted, so the
                    # output stays continuous with the pressed gain of 1.0
                    self._release_at = now_ms
        else:
            self._candidate_since = None
            self._candidate = raw

        if self.pressed:
            return 1.0
        if self._release_at is None or self.release_ms == 0:
            return 0.0
        elapsed = now_ms - self._release_at
        if elapsed >= self.release_ms:
            return 0.0
        return math.exp(-max(0.0, elapsed) / self._tau)
