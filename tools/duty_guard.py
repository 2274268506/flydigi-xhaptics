#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Motor duty-cycle governor, reimplemented from the published idea.

DfoVibration protects rotor motors from sustained full drive: either motor
above 85% continuously for 10 s is clamped to 60% for 5 s. Here the thresholds
are cap-relative so they work with this project's 0.06 sample cap and any
future cap. Pure and offline-testable; no code was copied from DfoVibration.

The original per-sample threshold compared each instantaneous sample against
the threshold and reset the sustained timer on any dip below it. That is
defeated by alternating waveforms: a full-scale 80 Hz sine crosses zero every
half-cycle and resets the timer on every zero crossing, so it never trips while
a constant DC level does. The governor now compares a peak-hold envelope (fast
attack, slow release) against the same threshold, so sustained full-amplitude
output of any waveform trips the clamp, while genuine drops still release the
envelope and reset the timer.
"""
import math

from safety_limits import SAMPLE_CAP
HIGH = 0.85
WINDOW_SECONDS = 10.0
COOLDOWN_SECONDS = 5.0
CAP_RATIO = 0.60
RELEASE_SECONDS = 0.5


def _clamp(value, ceiling):
    return max(-ceiling, min(ceiling, value))


class DutyGuard:
    def __init__(self, sample_cap=SAMPLE_CAP, high=HIGH, window_seconds=WINDOW_SECONDS,
                 cooldown_seconds=COOLDOWN_SECONDS, cap_ratio=CAP_RATIO, release_seconds=RELEASE_SECONDS):
        if not math.isfinite(sample_cap) or sample_cap <= 0:
            raise ValueError('sample cap must be finite and positive')
        if not math.isfinite(high) or not 0 < high <= 1:
            raise ValueError('high must be finite and within (0, 1]')
        if not math.isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError('window must be finite and positive')
        if not math.isfinite(cooldown_seconds) or cooldown_seconds <= 0:
            raise ValueError('cooldown must be finite and positive')
        if not math.isfinite(cap_ratio) or not 0 < cap_ratio < 1:
            raise ValueError('cap ratio must be finite and within (0, 1)')
        if not math.isfinite(release_seconds) or release_seconds <= 0:
            raise ValueError('release must be finite and positive')
        self.cap = sample_cap
        self.threshold = sample_cap * high
        self.ceiling = sample_cap * cap_ratio
        self.window = window_seconds
        self.cooldown = cooldown_seconds
        self.release = release_seconds
        self.state = {'left': {'entered_at': None, 'limited_until': None, 'envelope': 0.0, 'last_now': None},
                      'right': {'entered_at': None, 'limited_until': None, 'envelope': 0.0, 'last_now': None}}
        self.limited_reports = 0

    def _envelope(self, state, magnitude, now):
        """Peak-hold envelope with exponential release toward zero.

        Attack is instant (take the larger of the new magnitude and the decayed
        previous envelope); release decays the held peak by ``exp(-dt/release)``.
        A full-scale sine re-peaks faster than it decays for any frequency whose
        half-period is short compared to ``release``, so it reads as sustained
        full amplitude instead of being reset by every zero crossing.
        """
        if state['last_now'] is None:
            state['envelope'] = magnitude
        else:
            dt = max(0.0, now - state['last_now'])
            state['envelope'] = max(magnitude, state['envelope'] * math.exp(-dt / self.release))
        state['last_now'] = now
        return state['envelope']

    def _govern(self, value, now, side):
        if not math.isfinite(value):
            value = 0.0
        st = self.state[side]
        envelope = self._envelope(st, abs(value), now)
        if st['limited_until'] is not None:
            if now >= st['limited_until']:
                st['limited_until'] = None
                st['entered_at'] = None
            else:
                self.limited_reports += 1
                return _clamp(value, self.ceiling)
        if envelope >= self.threshold:
            if st['entered_at'] is None:
                st['entered_at'] = now
            elif now - st['entered_at'] >= self.window:
                st['limited_until'] = now + self.cooldown
                st['entered_at'] = None
                self.limited_reports += 1
                return _clamp(value, self.ceiling)
        else:
            st['entered_at'] = None
        return value

    def apply(self, left, right, now):
        return self._govern(left, now, 'left'), self._govern(right, now, 'right')

    def stats(self):
        return {'cap': self.cap, 'threshold': round(self.threshold, 6),
                'ceiling': round(self.ceiling, 6), 'window_seconds': self.window,
                'cooldown_seconds': self.cooldown, 'release_seconds': self.release,
                'limited_reports': self.limited_reports,
                'envelope_left': round(self.state['left']['envelope'], 6),
                'envelope_right': round(self.state['right']['envelope'], 6),
                'limited_now': any(st['limited_until'] is not None for st in self.state.values())}
