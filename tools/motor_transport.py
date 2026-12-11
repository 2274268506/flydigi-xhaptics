# SPDX-License-Identifier: GPL-3.0-or-later
"""Guarded live waveform transport with bounded trace and lifetime counters."""
from collections import deque
import time
from grip_probe import Volatile
from trigger_route import frame_allowed


def live_report_allowed(report):
    # Structural admission matching the reference Apex6 encoder; allows a
    # bounded trigger column only when its route/enable bits agree.
    return frame_allowed(report)


class LiveTransport(Volatile):
    def __init__(self, ctrl, frames, trace_limit=None):
        super().__init__(ctrl, frames)
        if trace_limit is not None:
            if type(trace_limit) is not int or trace_limit < 1:
                raise ValueError('trace_limit must be a positive integer')
            self.trace = deque(maxlen=trace_limit)
        self.write_attempts = self.write_completed = self.write_failures = 0
        self.write_total_us = self.write_max_us = 0

    def write_stats(self):
        if not self.write_attempts:
            return None
        return {'writes': self.write_attempts, 'completed': self.write_completed,
                'max_us': self.write_max_us,
                'mean_us': round(self.write_total_us / self.write_attempts, 1),
                'failures': self.write_failures, 'scope': 'all live waveform write attempts'}

    def send(self, report, **kwargs):
        if not live_report_allowed(report):
            return super().send(report, **kwargs)
        if not self.admitted or kwargs.get('wait') != 0:
            raise ValueError('Live motor writes require admitted session and zero ACK wait')
        started = time.monotonic_ns()
        record = {'request_hex': bytes(report).hex(), 'monotonic_ns': started}
        self.trace.append(record)
        try:
            self.ctrl.check_connected()
            reply = self.ctrl.send(report, **kwargs)
            record['transport_write_completed'] = True
            self.write_completed += 1
            return reply
        except Exception as exc:
            record['error'] = str(exc)
            self.write_failures += 1
            raise
        finally:
            duration = (time.monotonic_ns() - started) // 1000
            record['write_duration_us'] = duration
            self.write_attempts += 1
            self.write_total_us += duration
            self.write_max_us = max(self.write_max_us, duration)


