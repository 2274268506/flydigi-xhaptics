#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline CLI: trigger_preview JSON -> 1 kHz per-side sample JSON.

Input JSON: {"left": <trigger_preview side>, "right": <trigger_preview side>,
"left_press": [{"t_ms":..,"pressed":..}], "right_press": [...], "duration_ms": N}.
Writes a NEW output file only (existing paths refused). Never opens a device,
never plays audio, never writes a controller.
"""
import argparse
import json
import os
import sys

MAX_INPUT_BYTES = 256 * 1024      # same spirit as offline_grip_mix.load_timeline
MAX_DURATION_MS = 600_000         # 10 minutes at 1 kHz

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trigger_render as tr  # noqa: E402


def run(spec, out_path, trigger_cap=tr.MAX_CAP):
    if os.path.lexists(out_path):
        raise FileExistsError('refusing to overwrite existing path: ' + out_path)
    if not isinstance(spec, dict):
        raise ValueError('input must be a JSON object')
    for key in ('left_press', 'right_press'):
        if not isinstance(spec.get(key, []), list):
            raise ValueError(key + ' must be a list')
    duration = spec.get('duration_ms')
    if type(duration) is not int or not 0 <= duration <= MAX_DURATION_MS:
        raise ValueError('duration_ms must be an integer within 0..%d' % MAX_DURATION_MS)
    t0 = 0
    left_ev = tr.events_from_preview(spec.get('left'), t0)
    right_ev = tr.events_from_preview(spec.get('right'), t0)
    result = tr.render(left_ev, right_ev, spec.get('left_press', []),
                       spec.get('right_press', []), duration, trigger_cap)
    with open(out_path, 'x', encoding='utf-8') as f:
        json.dump(result, f)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description='Offline trigger preview -> 1kHz samples; no device access.')
    ap.add_argument('--input', required=True, help='trigger preview JSON (read only)')
    ap.add_argument('--out', required=True, help='new output JSON path (must not exist)')
    ap.add_argument('--trigger-cap', type=float, default=tr.MAX_CAP,
                    help='sample cap in (0, 0.06]; default 0.06')
    args = ap.parse_args(argv)
    if os.path.getsize(args.input) > MAX_INPUT_BYTES:
        raise ValueError('input exceeds %d bytes' % MAX_INPUT_BYTES)
    with open(args.input, encoding='utf-8') as f:
        spec = json.loads(f.read(MAX_INPUT_BYTES + 1))
    result = run(spec, args.out, args.trigger_cap)
    print('rendered rate_hz=%d peak=%.4f cap=%.4f samples=%d -> %s'
          % (result['rate_hz'], result['peak'], result['cap'],
             len(result['left']), args.out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
