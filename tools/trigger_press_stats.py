#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline press statistics for saved pressure traces (read-only, no device access).

Input is a sequence of raw 0..255 trigger travel values, one per 8 ms report tick, as
saved in ``pcm-frames.jsonl`` (record field ``pressure`` = [left, right]).

A *press* starts when travel rises from at most ``rest`` to at least ``high`` and ends
when it falls back to at most ``rest``. For each press the module reports how many ticks
were spent at an intermediate value (``rest < v < 255``) while rising, the largest
single-tick step, and the plateau length. A trace with no intermediate values and only
0/255 plateaus is *binary*; one with intermediate values on the rise is *linear*.

It also replays a trace through ``TriggerModeSelector`` to show when and how it decides.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from trigger_mode import TriggerModeSelector  # noqa: E402

TICK_MS = 8.0
REST = 8       # at or below this the trigger counts as released
HIGH = 128     # at or above this a press counts as reached


def load_pressure(path):
    """Return ``[(left, right), ...]`` from a pcm-frames.jsonl file; bad lines are skipped."""
    out = []
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            pair = record.get('pressure')
            if isinstance(pair, list) and len(pair) == 2 and all(
                    isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in pair):
                out.append((pair[0], pair[1]))
    return out


def presses(values, rest=REST, high=HIGH):
    """Split one side's samples into presses; return a list of dicts."""
    result, i, n = [], 0, len(values)
    while i < n:
        if values[i] > rest:
            start = i
            while i < n and values[i] > rest:
                i += 1
            segment = values[start:i]
            peak = max(segment)
            # rising part: from the segment start to the first sample at the peak
            rise = segment[:segment.index(peak) + 1]
            steps = [b - a for a, b in zip([0] + rise[:-1], rise)]
            result.append({
                'start_tick': start, 'ticks': len(segment), 'peak': peak,
                'reached_high': peak >= high,
                'rise_ticks': len(rise),
                'intermediate_rise_ticks': sum(1 for v in rise if rest < v < 255),
                'max_step': max(steps) if steps else 0,
                'plateau_ticks_at_255': sum(1 for v in segment if v == 255),
            })
        else:
            i += 1
    return result


def classify(values, rest=REST, high=HIGH):
    """Return ``binary``, ``linear``, ``idle`` (no press) or ``mixed``."""
    ps = [p for p in presses(values, rest, high) if p['reached_high']]
    if not ps:
        return 'idle'
    with_mid = sum(1 for p in ps if p['intermediate_rise_ticks'] > 0)
    if with_mid == 0 and all(v in (0, 255) for v in values):
        return 'binary'
    if with_mid == len(ps):
        return 'linear'
    return 'mixed'


def replay_selector(values, **kwargs):
    """Feed a side's samples to a TriggerModeSelector; return decision details.

    ``ever_binary`` is True if the selector was in binary mode at any tick, even if it
    later corrected itself to linear after an intermediate value.
    """
    selector = TriggerModeSelector(**kwargs)
    decided_tick, mode, ever_binary = None, selector.mode, False
    for tick, value in enumerate(values):
        selector.gain(tick * TICK_MS, value)
        ever_binary = ever_binary or selector.mode == 'binary'
        if decided_tick is None and selector.mode != mode:
            decided_tick, mode = tick, selector.mode
    return {'final_mode': selector.mode, 'decided_tick': decided_tick, 'ever_binary': ever_binary,
            'clean_presses': selector.clean_presses}


def sweep_required_presses(traces, counts=(1, 2, 3, 4)):
    """For each ``binary_presses_required``, how traces of each class are decided.

    ``traces`` maps a name to a list of values. Only traces with a classification of
    ``binary`` or ``linear`` are reported. The key figures are whether linear traces ever
    enter binary mode (a misclassification) and when binary traces are decided.
    """
    table = {}
    for count in counts:
        row = {'binary_decided': 0, 'binary_total': 0, 'binary_decided_ticks': [],
               'linear_ever_binary': 0, 'linear_total': 0}
        for values in traces.values():
            kind = classify(values)
            if kind not in ('binary', 'linear'):
                continue
            info = replay_selector(values, binary_presses_required=count)
            if kind == 'binary':
                row['binary_total'] += 1
                if info['final_mode'] == 'binary':
                    row['binary_decided'] += 1
                    row['binary_decided_ticks'].append(info['decided_tick'])
            else:
                row['linear_total'] += 1
                row['linear_ever_binary'] += int(info['ever_binary'])
        table[count] = row
    return table


def gate_response(values, press_threshold=128, debounce_ms=10.0, release_ms=150.0):
    """Run a BinaryTriggerGate over a trace; return press count and onset delays in ticks.

    The onset delay is the number of ticks between the raw rising edge and the first
    tick at which the gate output reaches 1.0.
    """
    from binary_trigger_gate import BinaryTriggerGate
    gate = BinaryTriggerGate(press_threshold=press_threshold, debounce_ms=debounce_ms, release_ms=release_ms)
    outputs = [gate.step(tick * TICK_MS, value) for tick, value in enumerate(values)]
    delays, accepted = [], 0
    previous_raw = False
    for tick, value in enumerate(values):
        raw = value >= press_threshold
        if raw and not previous_raw:
            for later in range(tick, len(values)):
                if outputs[later] >= 1.0:
                    delays.append(later - tick)
                    accepted += 1
                    break
                if values[later] < press_threshold:
                    break      # pulse ended before the gate accepted it
        previous_raw = raw
    raw_edges = sum(1 for a, b in zip([0] + list(values[:-1]), values) if a < press_threshold <= b)
    return {'raw_presses': raw_edges, 'accepted_presses': accepted,
            'onset_delay_ticks_max': max(delays) if delays else None,
            'onset_delay_ticks_min': min(delays) if delays else None}


def sweep_gate(traces, thresholds=(1, 32, 64, 128, 192, 254), debounces=(0.0, 8.0, 10.0, 16.0, 24.0, 32.0)):
    """Press counts and onset delays over binary traces for each threshold / debounce."""
    table = []
    for threshold in thresholds:
        for debounce in debounces:
            raw = accepted = 0
            delays_max = []
            for values in traces.values():
                if classify(values) != 'binary':
                    continue
                info = gate_response(values, press_threshold=threshold, debounce_ms=debounce)
                raw += info['raw_presses']
                accepted += info['accepted_presses']
                if info['onset_delay_ticks_max'] is not None:
                    delays_max.append(info['onset_delay_ticks_max'])
            table.append({'press_threshold': threshold, 'debounce_ms': debounce, 'raw_presses': raw,
                          'accepted_presses': accepted, 'onset_delay_ticks_max': max(delays_max) if delays_max else None})
    return table


def analyse(pairs, **selector_kwargs):
    """Statistics for both sides of one trace."""
    sides = {}
    for index, name in enumerate(('left', 'right')):
        values = [pair[index] for pair in pairs]
        ps = presses(values)
        sides[name] = {
            'ticks': len(values),
            'distinct_values': len(set(values)),
            'classification': classify(values),
            'press_count': len([p for p in ps if p['reached_high']]),
            'presses': ps,
            'selector': replay_selector(values, **selector_kwargs),
        }
    return sides


def plateaus(values):
    """Run lengths in ticks of constant value, as ``(value, ticks)`` pairs."""
    out = []
    for value in values:
        if out and out[-1][0] == value:
            out[-1][1] += 1
        else:
            out.append([value, 1])
    return [tuple(item) for item in out]


def full_report(paths):
    """Per-trace statistics plus the required-press and gate sweeps over binary/linear traces."""
    traces, per_trace = {}, {}
    for path in paths:
        pairs = load_pressure(path)
        if not pairs:
            continue
        per_trace[path] = analyse(pairs)
        for index, name in enumerate(('left', 'right')):
            traces['%s:%s' % (path, name)] = [pair[index] for pair in pairs]
    binary_plateaus = [ticks for values in traces.values() if classify(values) == 'binary'
                       for value, ticks in plateaus(values) if value == 255]
    return {'per_trace': per_trace,
            'required_presses_sweep': sweep_required_presses(traces),
            'gate_sweep': sweep_gate(traces),
            'binary_pressed_plateau_ticks_min': min(binary_plateaus) if binary_plateaus else None,
            'tick_ms': TICK_MS}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='+', help='pcm-frames.jsonl files (read only)')
    parser.add_argument('--json', action='store_true', help='print full JSON instead of the summary table')
    parser.add_argument('--sweep', action='store_true', help='print the required-press and gate sweeps')
    parser.add_argument('--out', help='write the full report to this NEW file (refuses to overwrite)')
    args = parser.parse_args(argv)
    if args.out or args.sweep:
        report = full_report(args.files)
        if args.out:
            with open(args.out, 'x', encoding='utf-8') as handle:
                json.dump(report, handle, ensure_ascii=False, indent=2)
                handle.write('\n')
        if args.sweep:
            print('binary_presses_required sweep (decided/total binary traces; linear traces that ever entered binary)')
            for count, row in report['required_presses_sweep'].items():
                print('  K=%s binary %d/%d decided at ticks %s | linear misclassified %d/%d' % (
                    count, row['binary_decided'], row['binary_total'], row['binary_decided_ticks'],
                    row['linear_ever_binary'], row['linear_total']))
            print('gate sweep (accepted/raw presses, worst onset delay in ticks of %.0f ms)' % TICK_MS)
            for row in report['gate_sweep']:
                print('  threshold=%-3d debounce=%-4.0f accepted %d/%d delay_max=%s' % (
                    row['press_threshold'], row['debounce_ms'], row['accepted_presses'], row['raw_presses'],
                    row['onset_delay_ticks_max']))
            print('shortest pressed plateau in binary traces: %s ticks' % report['binary_pressed_plateau_ticks_min'])
        return 0
    report = {}
    for path in args.files:
        report[path] = analyse(load_pressure(path))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    for path, sides in report.items():
        for name, info in sides.items():
            if info['press_count'] == 0:
                continue
            mids = [p['intermediate_rise_ticks'] for p in info['presses'] if p['reached_high']]
            print('%s %-5s %-6s presses=%d mid_rise_ticks(min/max)=%d/%d selector=%s@%s' % (
                os.path.basename(os.path.dirname(path))[10:25], name, info['classification'], info['press_count'],
                min(mids), max(mids), info['selector']['final_mode'], info['selector']['decided_tick']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
