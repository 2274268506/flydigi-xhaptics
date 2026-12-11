# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure native-rumble response mapping, usable by PCM and DSP input adapters."""
import math
from trigger_curve import TriggerCurve


class RumbleMapping:
    def __init__(self, points=((0, 0), (50, 50), (100, 100)), attack_ms=8):
        if isinstance(attack_ms, bool) or not isinstance(attack_ms, (int, float)) or not math.isfinite(attack_ms) or not 0 <= attack_ms <= 100:
            raise ValueError('attack_ms must be within 0..100')
        self.curve = TriggerCurve(points)
        self.attack_samples = round(attack_ms * 48)
        self.levels = [0.0, 0.0]

    def reset(self):
        self.levels = [0.0, 0.0]

    def block(self, left, right, count=384):
        targets = []
        for value in (left, right):
            if type(value) is not int or not 0 <= value <= 65535:
                raise ValueError('rumble magnitude must be integer 0..65535')
            targets.append(self.curve.strength_at(value * 100 / 65535) / 100)
        starts = list(self.levels)
        output = []
        for i in range(count):
            alpha = min(1.0, (i + 1) / self.attack_samples) if self.attack_samples else 1.0
            output.append(tuple(a + (b-a)*alpha for a,b in zip(starts, targets)))
        self.levels = list(output[-1]) if output else starts
        return output
