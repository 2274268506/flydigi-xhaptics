#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline trigger-preview -> 1 kHz per-side waveform renderer.

Pure function of (trigger_preview events, press timeline). It never opens a
device, never plays audio and never writes a controller. Output samples are
bounded to [0, trigger_cap] with trigger_cap <= 0.06 (the project safety
ceiling). A held vibration level is rendered as a constant plateau while the
trigger is pressed; released or invalid effects are silent. Frequency is kept
as metadata only: APEX 6 triggers are vibration-only, so no carrier is
synthesized here.
"""
import math

RATE_HZ = 1000
from safety_limits import SAMPLE_CAP as MAX_CAP


def _check_cap(trigger_cap):
    if type(trigger_cap) not in (int, float) or isinstance(trigger_cap, bool) \
            or not math.isfinite(trigger_cap) or not 0 < trigger_cap <= MAX_CAP:
        raise ValueError('trigger_cap must be finite and within (0, MAX_CAP]')
    return float(trigger_cap)


def level_plateau(level, duration_ms, trigger_cap=MAX_CAP):
    """Constant 1 kHz plateau for a 0..1 level, scaled to the cap."""
    cap = _check_cap(trigger_cap)
    if type(level) not in (int, float) or isinstance(level, bool) or not math.isfinite(level) \
            or not 0 <= level <= 1:
        raise ValueError('level must be finite and within 0..1')
    if type(duration_ms) is not int or duration_ms < 0:
        raise ValueError('duration_ms must be a non-negative integer')
    value = round(level * cap, 6)
    return [value] * duration_ms


def render_side(events, press_timeline, duration_ms, trigger_cap=MAX_CAP):
    """Render one trigger side in a single monotonic pass.

    events: list of {'t_ms': int, 'level': float|None}; level None = silent /
        invalid. The most recent event at or before t governs the plateau.
    press_timeline: list of {'t_ms': int, 'pressed': bool}.
        Output is nonzero only while pressed (binary microswitch model).
    Complexity is O(duration_ms + len(events) + len(press_timeline)).
    """
    cap = _check_cap(trigger_cap)
    if type(duration_ms) is not int or duration_ms < 0:
        raise ValueError('duration_ms must be a non-negative integer')
    ev = sorted(events, key=lambda e: e['t_ms'])
    pr = sorted(press_timeline, key=lambda e: e['t_ms'])
    out = [0.0] * duration_ms
    pi = ei = 0
    pressed = False
    level = None
    for t in range(duration_ms):
        while pi < len(pr) and pr[pi]['t_ms'] <= t:
            pressed = bool(pr[pi]['pressed'])
            pi += 1
        while ei < len(ev) and ev[ei]['t_ms'] <= t:
            level = ev[ei]['level']
            ei += 1
        if not pressed or level is None:
            continue
        if type(level) not in (int, float) or isinstance(level, bool) or not math.isfinite(level) \
                or not 0 <= level <= 1:
            raise ValueError('event level must be finite and within 0..1 or None')
        out[t] = round(level * cap, 6)
    return out


def render(left_events, right_events, left_press, right_press, duration_ms, trigger_cap=MAX_CAP):
    """Return {'rate_hz', 'left', 'right', 'peak', 'cap'} at 1 kHz."""
    cap = _check_cap(trigger_cap)
    left = render_side(left_events, left_press, duration_ms, cap)
    right = render_side(right_events, right_press, duration_ms, cap)
    peak = max(max(left, default=0.0), max(right, default=0.0))
    return {'rate_hz': RATE_HZ, 'left': left, 'right': right,
            'peak': round(peak, 6), 'cap': cap}


def events_from_preview(preview_side, t_ms=0):
    """Convert one trigger_preview side (from adaptive_trigger_map) to an event.

    Only the 'trigger_sample' field (already binary-gated and capped) is used;
    the held level is recovered from it so the cap is never exceeded.
    """
    if not isinstance(preview_side, dict):
        return []
    sample = preview_side.get('trigger_sample', 0.)
    if not isinstance(sample, (int, float)) or isinstance(sample, bool) or not math.isfinite(sample) \
            or sample < 0 or sample > MAX_CAP:
        return [{'t_ms': t_ms, 'level': None}]
    if sample == 0:
        return [{'t_ms': t_ms, 'level': None}]
    level = min(1.0, sample / MAX_CAP)
    return [{'t_ms': t_ms, 'level': level}]
