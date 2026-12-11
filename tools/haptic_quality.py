# SPDX-License-Identifier: GPL-3.0-or-later
"""Memoryless peak shaping before the safety cap; no gain boost or noise.

Below 2/3 of the cap, soft mode is identical to hard mode. Above that knee,
the slope falls smoothly toward zero, approaching the same cap. This avoids
flat-topping scaled DSP samples before pressure/voice/duty attenuation. It
does not add quantization levels or recover details absent from the DSP.
"""
import math

MODES = ('hard', 'soft')


from safety_limits import SAMPLE_CAP


def shape_sample(value, cap=SAMPLE_CAP, mode='hard'):
    if mode not in MODES:
        raise ValueError('peak shaping must be hard or soft')
    if not math.isfinite(cap) or not 0 < cap <= SAMPLE_CAP:
        raise ValueError('sample cap must be within (0, %s]' % SAMPLE_CAP)
    if not math.isfinite(value):
        raise ValueError('nonfinite haptic sample')
    magnitude = abs(value)
    if mode == 'hard':
        return max(-cap, min(cap, value))
    knee = cap * (2 / 3)
    if magnitude <= knee:
        return value
    width = cap - knee
    shaped = knee + width * ((magnitude - knee) / (width + magnitude - knee))
    return math.copysign(min(cap, shaped), value)
