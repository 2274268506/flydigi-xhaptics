# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared accounting for completed DSP/PCM waveform sends."""
import time


def record_completed_frame(result, frame, grip_peak, trigger_peak, trigger_enabled=False):
    """Call only after the emitter succeeds. Return whether this is first nonzero."""
    result['reports_sent'] = result.get('reports_sent', 0) + 1
    if grip_peak:
        result['float_nonzero_blocks'] = result.get('float_nonzero_blocks', 0) + 1
    if trigger_peak:
        result['trigger_nonzero_blocks'] = result.get('trigger_nonzero_blocks', 0) + 1
    if trigger_enabled:
        result['trigger_reports'] = result.get('trigger_reports', 0) + 1
    encoded_peak = max(abs(value - 128) for value in frame[5:29])
    result['encoded_peak_delta_from_128'] = max(result.get('encoded_peak_delta_from_128', 0), encoded_peak)
    if not encoded_peak:
        return False
    result['nonzero_reports'] = result.get('nonzero_reports', 0) + 1
    first = result['nonzero_reports'] == 1
    if first:
        result['first_nonzero_monotonic_ns'] = time.monotonic_ns()
    return first
