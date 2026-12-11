# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared pressure/motor policy adapter for independent DSP and PCM profiles."""
import math

PCM_TRIGGER_MODES = ('linear', 'auto')
PCM_TRIGGER_MOTORS = ('off', 'hold', 'pulse')


def trigger_mode_args(profile, *, prefix='pcm_trigger'):
    """Validate either mode's saved policy and adapt it to shared worker flags.

    Worker flag names retain their historical PCM spelling for compatibility.
    Saved keys are selected explicitly by prefix and never rewritten.
    """
    args = []
    mode = profile.get(prefix + '_mode', 'linear')
    if mode not in PCM_TRIGGER_MODES:
        raise ValueError(prefix + '_mode must be linear or auto')
    motor = profile.get(prefix + '_motor', 'off')
    if motor not in PCM_TRIGGER_MOTORS:
        raise ValueError(prefix + '_motor must be off, hold or pulse')
    if mode == 'auto' and motor != 'off':
        raise ValueError(prefix + ' auto mode and motor are mutually exclusive')
    if mode != 'linear':
        args += ['--pcm-trigger-mode', mode]
    if motor != 'off':
        args += ['--pcm-trigger-motor', motor]
        for key, flag in ((prefix + '_motor_release_ms', '--pcm-trigger-motor-release-ms'),
                          (prefix + '_motor_pulse_ms', '--pcm-trigger-motor-pulse-ms')):
            if key in profile:
                value = profile[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)) \
                        or not math.isfinite(value) or not 0 <= value <= 1000:
                    raise ValueError(key + ' must be finite and within 0..1000 ms')
                args += [flag, str(float(value))]
    return args


DSP_LEGACY_FIELDS = {
    'dsp_rumble_trigger': ('pcm_trigger', False),
    'dsp_rumble_trigger_multiplier': ('pcm_rumble_trigger_multiplier', 1),
    'dsp_rumble_trigger_mode': ('pcm_trigger_mode', 'linear'),
    'dsp_rumble_trigger_motor': ('pcm_trigger_motor', 'off'),
    'dsp_rumble_trigger_motor_release_ms': ('pcm_trigger_motor_release_ms', 150),
    'dsp_rumble_trigger_motor_pulse_ms': ('pcm_trigger_motor_pulse_ms', 150),
}


def independent_dsp_profile(profile):
    """Snapshot legacy values without modifying the caller's profile.

    Apply before edits are merged, so editing PCM cannot migrate new PCM values
    into the independent DSP policy. Explicit DSP values always win.
    """
    result = dict(profile)
    for key, (legacy, default) in DSP_LEGACY_FIELDS.items():
        result.setdefault(key, profile.get(legacy, default))
    result.pop('dsp_rumble_trigger_gain', None)
    return result
