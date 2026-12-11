#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pressure-linked trigger gating and grip ducking.

Defaults follow the extracted game profile: trigger mix starts at 10% travel,
reaches full at 20%, and grips duck by 20% while a trigger is active. Values are
pure; the caller supplies 0..255 LT/RT travel from the physical evdev node.
"""
import math

START_PCT = 10.0
FULL_PCT = 20.0
DUCK_PCT = 20.0


def pressure_gain(value, start_pct=START_PCT, full_pct=FULL_PCT, curve=1.0, response=None):
    """Map 0..255 trigger travel to a 0..1 mix gain.

    ``response`` is an optional trigger_curve.TriggerCurve (travel % -> strength %).
    When it is given, start/full/curve are ignored and the gain is the curve value
    divided by 100. When it is None (the default), the linear ramp is used unchanged.
    """
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255:
        raise ValueError('travel must be an integer within 0..255')
    pct = value / 255.0 * 100.0
    if response is not None:
        return min(1.0, max(0.0, response.strength_at(pct) / 100.0))
    if not math.isfinite(start_pct) or not math.isfinite(full_pct) or not 0 <= start_pct < full_pct <= 100:
        raise ValueError('start/full percentages must satisfy 0 <= start < full <= 100')
    if not math.isfinite(curve) or curve <= 0:
        raise ValueError('curve must be finite and positive')
    if pct <= start_pct:
        return 0.0
    return min(1.0, max(0.0, ((pct - start_pct) / (full_pct - start_pct)) ** curve))


def gains(left_value, right_value, **kwargs):
    """Return ``(left_gain, right_gain)`` for the two travel readings."""
    return pressure_gain(left_value, **kwargs), pressure_gain(right_value, **kwargs)


def apply(trigger_pairs, grip_pairs, left_gain, right_gain, duck_pct=DUCK_PCT):
    """Scale trigger sides by travel and duck grips while either trigger is active."""
    if len(trigger_pairs) != 8 or len(grip_pairs) != 8:
        raise ValueError('pressure mixer expects eight trigger and grip pairs')
    for gain in (left_gain, right_gain):
        if not math.isfinite(gain) or not 0 <= gain <= 1:
            raise ValueError('pressure gains must be finite and within 0..1')
    if not math.isfinite(duck_pct) or not 0 <= duck_pct <= 100:
        raise ValueError('duck percentage must be finite and within 0..100')
    duck = 1.0 - (duck_pct / 100.0) * max(left_gain, right_gain)
    scaled_trigger = [(left * left_gain, right * right_gain) for left, right in trigger_pairs]
    scaled_grip = [(left * duck, right * duck) for left, right in grip_pairs]
    return scaled_trigger, scaled_grip, duck


def transfer(trigger_pairs, grip_pairs, left_gain, right_gain):
    """Move ordinary rumble to pressed triggers, preserving unpressed grips."""
    triggers, grips, _ = apply(trigger_pairs, grip_pairs, left_gain, right_gain, duck_pct=0)
    grips = [(0.0 if left_gain > 0 else left,
              0.0 if right_gain > 0 else right) for left, right in grips]
    return triggers, grips, 1.0
