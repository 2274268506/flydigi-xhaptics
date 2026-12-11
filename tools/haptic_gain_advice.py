#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline gain-range advice from observed native-haptic peaks.

Converts a source peak (int16 or a saved observer summary) into:
  * theoretical no-clip gain = cap / peak_norm
  * a safe gain that also reserves filter-overshoot margin
  * a recommended gain that keeps headroom for offline FIR ringing

No audio, controller, socket or motor access. This is arithmetic only; it does
not prove the resulting feel or that the observed peak is representative.
"""
import argparse
import json
import math
from pathlib import Path

CAP = 0.06
FILTER_OVERSHOOT = 1.1   # ~10% reserved for 769-tap FIR ringing on transients
HEADROOM = 0.8           # recommended peak stays at <= 80% of cap


def _quantized_delta(output_peak):
    # Shared with the rest of the offline tools (gpa6.quantize mirror).
    from dynamics import quantized_delta
    return quantized_delta(output_peak)


def advise(peak_int16, cap=CAP, filter_margin=FILTER_OVERSHOOT, headroom=HEADROOM):
    if type(peak_int16) is not int and not isinstance(peak_int16, float):
        raise ValueError('peak must be numeric')
    if isinstance(peak_int16, bool):
        raise ValueError('peak must be numeric')
    if not 0 < peak_int16 <= 32768:
        raise ValueError('peak must be within (0, 32768]')
    if not 0 < cap <= 0.06:
        raise ValueError('cap must be within (0, 0.06]')
    if not math.isfinite(filter_margin) or filter_margin < 1:
        raise ValueError('filter_margin must be >= 1')
    if not math.isfinite(headroom) or not 0 < headroom <= 1:
        raise ValueError('headroom must be within (0, 1]')
    peak_norm = peak_int16 / 32768.0
    theoretical = cap / peak_norm
    safe = cap / (peak_norm * filter_margin)
    recommended = safe * headroom
    # A fixed gain that cannot clip even for a full-scale (1.0) source, after
    # filter-overshoot margin. Independent of the observed peak; use this when
    # you cannot assume the content stays below the observed peak.
    universal_safe_max = cap / filter_margin

    def project(gain):
        out = gain * peak_norm
        return {'gain': round(gain, 4), 'output_peak': round(out, 4),
                'ratio_of_cap': round(out / cap, 3),
                'quantized_delta': _quantized_delta(out)}

    return {
        'peak_int16': round(peak_int16, 1), 'peak_norm': round(peak_norm, 6),
        'cap': cap,
        'theoretical_no_clip_gain': round(theoretical, 4),
        'safe_gain_with_filter_margin': round(safe, 4),
        'recommended_gain': round(recommended, 4),
        'recommended_estimate': project(recommended),
        'safe_estimate': project(safe),
        'current_default': project(0.03),
        'gain_interval': [round(recommended * 0.85, 4), round(safe, 4)],
        'universal_safe_gain_max': round(universal_safe_max, 4),
        'recommended_exceeds_universal_safe': recommended > universal_safe_max,
        'content_specific_gain_ceiling': round(min(safe, universal_safe_max), 4),
        'assumptions': [
            'gain is applied to the low-passed 1kHz waveform; source peak bound is conservative',
            f'{int(round((filter_margin - 1) * 100))}% margin reserved for FIR overshoot on transients',
            f'recommended peak stays at {int(headroom * 100)}% of cap {cap}',
            'peak is a maximum, not a percentile; using max is conservative and may under-use levels',
            'uses rounded peak only; real RMS/percentiles need a raw recording',
            f'universal_safe_gain_max={round(universal_safe_max,4)} is the fixed gain that cannot '
            'clip even a full-scale (1.0) source after filter margin; gain above it is content-specific',
        ],
        'limits': ['arithmetic guidance only; no feel or thermal acceptance',
                   'a single 120s peak may not represent other games/scenes',
                   'recommended_gain above universal_safe_gain_max assumes content stays near the '
                   'observed peak; louder scenes may clip',
                   'does not change any profile; apply by choosing --gain on the converter'],
    }


def advise_from_summary(summary, **kwargs):
    left = summary.get('pcm_peak_left')
    right = summary.get('pcm_peak_right')
    if not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
        raise ValueError('summary lacks pcm_peak_left/right')
    peak = max(left, right)
    result = advise(peak, **kwargs)
    nonzero_packets = summary.get('pcm_nonzero_packets')
    pcm_frames = summary.get('pcm_frames')
    result['source'] = {'peak_left': left, 'peak_right': right,
                        'nonzero_packets': nonzero_packets, 'pcm_frames': pcm_frames}
    if isinstance(nonzero_packets, int) and isinstance(pcm_frames, int) and pcm_frames:
        result['source']['active_packet_ratio'] = round(nonzero_packets / max(1, summary.get('pcm_observed') or 1), 3)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--peak-int16', type=float, help='Observed source peak magnitude in int16 units')
    group.add_argument('--summary', type=Path, help='Saved observer summary.json with pcm_peak_left/right')
    parser.add_argument('--cap', type=float, default=CAP)
    parser.add_argument('--headroom', type=float, default=HEADROOM)
    args = parser.parse_args()
    if args.summary:
        result = advise_from_summary(json.loads(args.summary.read_text()), cap=args.cap, headroom=args.headroom)
    else:
        result = advise(args.peak_int16, cap=args.cap, headroom=args.headroom)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
