# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded PCM segment accounting, independent of device ownership."""
import json
import time
from log_rotate import LogRotator
from session_record import atomic_json

COUNTERS = ('accepted', 'rejected', 'frames', 'reports_sent', 'nonzero_reports',
            'underruns', 'rumble_events', 'rumble_fallback_blocks', 'discarded_pairs', 'source_transitions')


class SegmentStats:
    def __init__(self, path, session_id, cycle, now):
        self.path, self.session_id, self.cycle = path, session_id, cycle
        self.started = now
        self.previous = {}
        self.segment = 0
        self.history = None
        self.errors = 0

    def save(self, snapshot, now, final=False):
        counters = {k: snapshot.get(k) or 0 for k in COUNTERS}
        record = {'session_id': self.session_id, 'cycle': self.cycle,
                  'segment': self.segment + 1, 'final': final,
                  'elapsed_seconds': max(0, now - self.started),
                  'sample_monotonic_ns': snapshot['sample_monotonic_ns'],
                  'source': snapshot.get('source'), 'totals': counters,
                  'delta': {k: v-self.previous.get(k, 0) for k, v in counters.items()}}
        try:
            atomic_json(self.path.with_name('pcm-segment-latest.json'), record)
            if self.history is None:
                self.history = LogRotator(self.path.with_name('pcm-segments.jsonl'),
                                          max_bytes=1024*1024, backups=2, append=True)
            self.history.write((json.dumps(record) + '\n').encode())
        except (OSError, ValueError):
            self.errors += 1
            return False
        self.segment += 1
        self.previous = counters
        self.started = now
        return True

    def close(self):
        if self.history is not None:
            self.history.close()


def pcm_status_snapshot(consumer, session_id, cycle, now_ns=None, result=None):
    now_ns = time.monotonic_ns() if now_ns is None else now_ns
    stats = consumer.stats
    last = stats.get('last_accepted_monotonic_ns')
    return {'session_id': session_id, 'cycle': cycle, 'sample_monotonic_ns': now_ns,
            'accepted': stats.get('accepted', 0), 'rejected': stats.get('rejected', 0),
            'nonzero_packets': stats.get('nonzero_packets', 0),
            'frames': stats.get('frames', 0),
            'source': getattr(consumer, 'source', 'waiting'),
            'source_transitions': stats.get('source_transitions', 0),
            'discarded_pairs': consumer.feed.discarded_pairs,
            'rumble_events': stats.get('rumble_events', 0),
            'rumble_fallback_blocks': stats.get('rumble_fallback_blocks', 0),
            'reject_reasons': dict(stats.get('reject_reasons', {})),
            'reports_sent': (result or {}).get('reports_sent'),
            'nonzero_reports': (result or {}).get('nonzero_reports'),
            'last_packet_nonzero': stats.get('last_packet_nonzero'),
            'last_accepted_monotonic_ns': last,
            'underruns': consumer.feed.underruns}


def publish_pcm_status(consumer, result, force=False):
    """Called by the output owner only. Readers never access mutable counters."""
    if not getattr(consumer, 'telemetry_enabled', False):
        return
    now = time.monotonic_ns()
    previous = getattr(consumer, 'telemetry_snapshot', None)
    if not force and previous is not None and now - previous['sample_monotonic_ns'] < 1_000_000_000:
        return
    consumer.telemetry_snapshot = pcm_status_snapshot(consumer, result.get('supervisor_session_id'),
                                                     result.get('supervisor_cycle'), now_ns=now, result=result)


def pcm_status_writer(path, consumer, session_id, cycle, done, result):
    segments = SegmentStats(path, session_id, cycle, time.monotonic()) if result.get('pcm_continuous') else None
    live_errors = 0
    close_errors = 0
    try:
        while not done.is_set():
            snapshot = consumer.telemetry_snapshot
            try:
                # Basic consumer health is independent of optional observation.
                atomic_json(path, snapshot)
            except (OSError, ValueError):
                live_errors += 1
            now = time.monotonic()
            if segments is not None and now - segments.started >= 30:
                segments.save(snapshot, now)
            if done.wait(1.0):
                break
    finally:
        if segments is not None:
            segments.save(consumer.telemetry_snapshot, time.monotonic(), final=True)
            try:
                segments.close()
            except (OSError, ValueError):
                close_errors += 1
        result['telemetry_live_write_errors'] = live_errors
        result['telemetry_write_errors'] = live_errors + close_errors + (segments.errors if segments is not None else 0)


