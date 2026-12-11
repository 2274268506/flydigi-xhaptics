# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared DSP source-selection policy contract."""
POLICIES = ('overlay', 'audio_first', 'native_first')
DEFAULT = 'overlay'


def validate_policy(value):
    if not isinstance(value, str) or value not in POLICIES:
        raise ValueError('DSP 原生混合策略必须为 overlay、audio_first 或 native_first')
    return value


def from_profile(profile):
    return validate_policy(profile.get('dsp_mix_policy', DEFAULT))


class AudioActivity:
    """Per-side hysteresis; silence releases immediately, samples stay untouched."""
    ENTER = 1e-4
    EXIT = 5e-5

    def __init__(self):
        self.active = [False, False]

    def update(self, pairs):
        for side in range(2):
            peak = max(abs(pair[side]) for pair in pairs)
            threshold = self.EXIT if self.active[side] else self.ENTER
            self.active[side] = peak >= threshold
        return tuple(self.active)
