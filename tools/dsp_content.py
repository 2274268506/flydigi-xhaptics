# SPDX-License-Identifier: GPL-3.0-or-later
"""Stateful 1 kHz DSP output voicing; independent of native feedback."""
import math

MODES = ('game', 'music', 'movie')

def read_mode(profile):
    mode = profile.get('dsp_content_mode', 'game')
    if mode not in MODES:
        raise ValueError('DSP 内容模式必须为 game、music 或 movie')
    return mode

class ContentFilter:
    def __init__(self, mode):
        self.mode = read_mode({'dsp_content_mode': mode})
        self.low = [0., 0.]
        self.energy = [0., 0.]
        self.gain = [1., 1.]
        # Time constants are in seconds at the fixed 1 kHz output rate.
        # Independent implementation; no upstream code is copied.
        attack, release = (.008, .12) if mode == 'music' else (.018, .22)
        self.attack = 1 - math.exp(-1 / (1000 * attack))
        self.release = 1 - math.exp(-1 / (1000 * release))
        cutoff = 180 if mode == 'music' else 120
        self.alpha = 1 - math.exp(-2 * math.pi * cutoff / 1000)

    def process(self, pairs):
        if self.mode == 'game':
            return pairs
        output = []
        for pair in pairs:
            result = []
            for side, value in enumerate(pair):
                self.low[side] += self.alpha * (value - self.low[side])
                self.energy[side] += .005 * (value * value - self.energy[side])
                rms = math.sqrt(max(0., self.energy[side]))
                target = .06 if self.mode == 'music' else .045
                desired = min(1., target / max(rms, 1e-12))
                coefficient = self.attack if desired < self.gain[side] else self.release
                self.gain[side] += coefficient * (desired - self.gain[side])
                scale = self.gain[side]
                # Bounded blend: no amplification or synthesized transients.
                voiced = .5 * value + .5 * self.low[side]
                result.append(voiced * scale)
            output.append(tuple(result))
        return output
