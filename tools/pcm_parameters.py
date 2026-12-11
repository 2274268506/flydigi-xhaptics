# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared numeric rules for saved PCM settings and output adapters."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class NumericOption:
    key: str
    label: str
    default: float
    minimum: float
    maximum: float
    include_minimum: bool = True
    step: float = .0001
    ui_minimum: float | None = None

    def public_schema(self):
        return {'default': self.default, 'minimum': self.minimum, 'maximum': self.maximum,
                'include_minimum': self.include_minimum, 'step': self.step,
                'ui_minimum': self.minimum if self.ui_minimum is None else self.ui_minimum}

    def validate(self, value):
        numeric = not isinstance(value, bool) and isinstance(value, (int, float))
        if (not numeric or value > self.maximum or
                (value < self.minimum if self.include_minimum else value <= self.minimum) or not math.isfinite(value)):
            interval = ('[' if self.include_minimum else '(') + f'{self.minimum:g}, {self.maximum:g}]'
            raise ValueError(f'{self.label} ({self.key}) 必须是 {interval} 范围内的有限数值')
        return float(value)

    def read(self, values):
        return self.validate(values.get(self.key, self.default))


GRIP_GAIN = NumericOption('pcm_grip_gain', 'PCM 握把增益', .3, 0, 1, False, ui_minimum=.01)
GRIP_BOOST = NumericOption('pcm_grip_boost', 'PCM 弱信号增强', 1, 1, 4, step=.01)
TRIGGER_GAIN = NumericOption('pcm_trigger_gain', 'PCM 扳机增益', .3, 0, 1, False, ui_minimum=.01)
RUMBLE_TRIGGER_MULTIPLIER = NumericOption('pcm_rumble_trigger_multiplier', '握把→扳机倍率', 1, 0, 4, step=.1)
DSP_TRIGGER_MULTIPLIER = NumericOption('dsp_rumble_trigger_multiplier', 'DSP 普通震动扳机倍率', 1, 0, 4, step=.1)
NUMERIC_OPTIONS = {option.key: option for option in (GRIP_GAIN, GRIP_BOOST, TRIGGER_GAIN, RUMBLE_TRIGGER_MULTIPLIER, DSP_TRIGGER_MULTIPLIER)}
