# SPDX-License-Identifier: GPL-3.0-or-later
"""Coexisting binary and linear trigger gains, chosen from the observed travel data.

- undecided (start, and after reset): the linear pressure ramp is used, which is the
  current behaviour, so an unknown trigger never loses its linear output.
- binary: enough clean presses seen (0 -> 255 with no intermediate value) and the
  BinaryTriggerGate output is used.
- linear: any intermediate travel value (0 < v < 255) was seen. A micro-switch never
  produces one, so this is decisive. The decision is sticky until reset(), so the
  mode does not flip during play.

The selector feeds both gates on every sample, so the binary gate's debounce and
release state is already settled when the mode is decided.

Known limit: a linear trigger pressed fast enough to skip every intermediate value
three times in a row would be classified binary. Pure functions, no device access.
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from binary_trigger_gate import BinaryTriggerGate, TRAVEL_MAX  # noqa: E402
from pressure_mix import pressure_gain  # noqa: E402

UNDECIDED = 'undecided'
BINARY = 'binary'
LINEAR = 'linear'


class TriggerModeSelector:
    def __init__(self, binary_presses_required=3, press_threshold=128, debounce_ms=10.0,
                 release_ms=150.0, linear_kwargs=None):
        if isinstance(binary_presses_required, bool) or not isinstance(binary_presses_required, int) \
                or not 1 <= binary_presses_required <= 1000:
            raise ValueError('binary_presses_required must be an integer within 1..1000')
        self.binary_presses_required = binary_presses_required
        self.binary = BinaryTriggerGate(press_threshold=press_threshold, debounce_ms=debounce_ms,
                                        release_ms=release_ms)
        self.linear_kwargs = dict(linear_kwargs or {})
        self.reset()

    def reset(self):
        self.mode = UNDECIDED
        self.clean_presses = 0
        self._prev = None

    def observe(self, travel):
        """Update the mode from one raw sample. Does not produce a gain."""
        if isinstance(travel, bool) or not isinstance(travel, int) or not 0 <= travel <= TRAVEL_MAX:
            raise ValueError('travel must be an integer within 0..%d' % TRAVEL_MAX)
        if self.mode == LINEAR:
            self._prev = travel
            return
        if 0 < travel < TRAVEL_MAX:
            self.mode = LINEAR
        elif self._prev == 0 and travel == TRAVEL_MAX:
            self.clean_presses += 1
            if self.clean_presses >= self.binary_presses_required:
                self.mode = BINARY
        self._prev = travel

    def gain(self, now_ms, travel):
        """Observe one sample, then return the 0..1 gain for the current mode."""
        self.observe(travel)
        binary_gain = self.binary.step(now_ms, travel)
        if self.mode == BINARY:
            return binary_gain
        # undecided and linear both use the linear ramp
        return pressure_gain(travel, **self.linear_kwargs)


def pair_gains(left_selector, right_selector, now_ms, left_travel, right_travel):
    """Return ``(left_gain, right_gain)`` from one selector per trigger side."""
    return left_selector.gain(now_ms, left_travel), right_selector.gain(now_ms, right_travel)
