# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure synthetic peak-shaping comparison; never records or opens a device."""
import argparse
import json
import math
from pathlib import Path
import statistics

from haptic_quality import shape_sample
from dynamics import quantized_delta
from safety_limits import SAMPLE_CAP, check_cap


def metrics(samples, cap):
    delta = [quantized_delta(value) for value in samples]
    return {'peak': max(map(abs, samples), default=0.),
            'rms': math.sqrt(statistics.mean(value * value for value in samples)) if samples else 0.,
            'at_cap_ratio': sum(abs(value) >= cap for value in samples) / max(1, len(samples)),
            'neutral_ratio': sum(value == 0 for value in delta) / max(1, len(delta)),
            'encoded_levels': len(set(delta)),
            'mean_delta': statistics.mean(delta) if delta else 0.,
            'scope': 'synthetic encoded metrics; neutral ratio is not perceptual detail or input silence detection'}


def evaluate(cap=SAMPLE_CAP):
    cap = check_cap(cap, 'evaluation cap')
    sr = 1000
    cases = {'silence': [0.] * sr,
             'weak_80hz_peak_0.33_of_cap': [cap / 3 * math.sin(2 * math.pi * 80 * i / sr) for i in range(sr)],
             'overloaded_80hz_peak_2x_cap': [cap * 2 * math.sin(2 * math.pi * 80 * i / sr) for i in range(sr)],
             'transient_decay': [cap * 3 * math.exp(-i/50) * math.sin(2*math.pi*110*i/sr) for i in range(sr)]}
    result = {}
    for name, source in cases.items():
        hard = [shape_sample(value, cap=cap) for value in source]
        soft = [shape_sample(value, cap=cap, mode='soft') for value in source]
        result[name] = {'hard': metrics(hard, cap), 'soft': metrics(soft, cap),
                        'bit_identical': hard == soft,
                        'soft_never_exceeds_hard': all(abs(s) <= abs(h) for s,h in zip(soft,hard))}
    return {'classification': 'synthetic offline comparison; no capture/HID; not subjective quality acceptance',
            'cap': cap, 'knee': round(cap * (2 / 3), 6), 'cases': result,
            'limits': ['soft attenuates peaks and may feel weaker', 'no added low-level gain, noise or quantization levels',
                       'at_cap_ratio counts samples against the selected runtime cap',
                       'encoded level usage alone does not prove finer sensation', 'real scene A/B still required']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--cap', type=float, default=SAMPLE_CAP,
                        help='runtime sample cap in (0,%s]; defaults to current shared cap' % SAMPLE_CAP)
    args = parser.parse_args()
    try:
        report = evaluate(args.cap)
    except ValueError as exc:
        parser.error(str(exc))
    text = json.dumps(report, indent=2, allow_nan=False) + '\n'
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text)
        print(args.out)
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
