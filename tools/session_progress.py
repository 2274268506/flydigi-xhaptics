# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only projection of process attempts and PCM statistics segments."""
import json


def nonnegative_integer(value):
    return value if type(value) is int and value >= 0 else None


def session_progress(summary, directory, continuous=False):
    progress = {'mode': 'continuous_pcm' if continuous else 'bounded_cycles',
                'consumer_starts': nonnegative_integer(summary.get('cycles_started')),
                'completed_runs': nonnegative_integer(summary.get('cycles_recorded')),
                'statistics_segments': None, 'latest_segment_final': None}
    if not continuous:
        return progress
    if not isinstance(summary.get('session_id'), str) or type(summary.get('latest_cycle')) is not int or summary['latest_cycle'] < 1:
        return progress
    try:
        with (directory / 'pcm-segment-latest.json').open('rb') as source:
            raw = source.read(8193)
        if len(raw) > 8192:
            return progress
        record = json.loads(raw)
        if not isinstance(record, dict) or record.get('session_id') != summary.get('session_id'):
            return progress
        if (type(record.get('cycle')) is not int or record['cycle'] != summary.get('latest_cycle')
                or record['cycle'] < 1 or type(record.get('segment')) is not int or record['segment'] < 1):
            return progress
        progress['statistics_segments'] = record['segment']
        progress['latest_segment_final'] = record.get('final') if type(record.get('final')) is bool else None
    except (OSError, ValueError):
        pass
    return progress
