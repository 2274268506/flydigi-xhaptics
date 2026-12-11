#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded HID writer thread prototype; not wired into the runtime.

The periodic loop performs the synchronous transport send inside the
8 ms budget. Real-session data (evidence/write-latency-20261207) shows a single
write tail up to ~30 ms, far beyond the period, with next-frame lateness reaching
~23.7 ms against the 24 ms abort. A 30 s hardware A/B proved this naive thread
design incompatible with the current controller claim: the session thread
holds ``ctrl.claim()``, so the writer thread fails with ``another thread is
using /dev/hidraw2``. A separate process (or a redesigned claim owner) is
required. The existing synchronous path remains the validated behavior.

The caller must:

* submit from the periodic loop only (single-threaded submit/close),
* call ``close()`` before sending cleanup/neutral frames, and only proceed when
  it returns True, so no stale waveform is written after (or concurrently with)
  cleanup.

Frames that cannot be queued before the capacity bound are dropped and counted,
never replayed. Pure and offline-testable; no device access.
"""
import queue
import threading
import time


class HidWriter:
    def __init__(self, send, capacity=4):
        if not callable(send):
            raise TypeError('send must be callable')
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError('capacity must be a positive integer')
        self._send = send
        self._queue = queue.Queue(maxsize=capacity)
        self._stop = threading.Event()
        self.error = None
        self.submitted = self.written = self.dropped = self.discarded = 0
        self.total_us = self.max_us = 0
        self.over_4ms = self.over_6ms = 0
        self._thread = threading.Thread(target=self._run, daemon=True, name='hid-writer')
        self._thread.start()

    def submit(self, frame):
        if self._stop.is_set() or self.error is not None:
            return False
        try:
            self._queue.put_nowait(bytes(frame))
            self.submitted += 1
            return True
        except queue.Full:
            self.dropped += 1
            return False

    def _run(self):
        while not self._stop.is_set():
            try:
                frame = self._queue.get(timeout=0.05)
            except queue.Empty:
                continue
            if self._stop.is_set():
                self._queue.task_done()
                break
            started = time.monotonic_ns()
            try:
                self._send(frame)
                self.written += 1
            except Exception as exc:  # transport error is surfaced, not retried
                self.error = str(exc)
                self._queue.task_done()
                return
            duration_us = (time.monotonic_ns() - started) // 1000
            self.total_us += duration_us
            self.max_us = max(self.max_us, duration_us)
            if duration_us >= 4000:
                self.over_4ms += 1
            if duration_us >= 6000:
                self.over_6ms += 1
            self._queue.task_done()

    def close(self):
        """Stop accepting, discard queued frames, wait for any in-flight write.

        Returns True when the writer thread has fully stopped, i.e. the caller
        may safely send cleanup frames itself. Returns False if a write is still
        blocked (the caller must then not write concurrently).
        """
        self._stop.set()
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
                self.discarded += 1
            except queue.Empty:
                break
        self._thread.join(timeout=10.0)
        return not self._thread.is_alive()

    def stats(self):
        return {'submitted': self.submitted, 'written': self.written, 'dropped': self.dropped,
                'discarded_on_close': self.discarded, 'max_us': self.max_us,
                'over_4ms': self.over_4ms, 'over_6ms': self.over_6ms,
                'mean_us': round(self.total_us / self.written, 1) if self.written else None,
                'error': self.error, 'stopped': not self._thread.is_alive()}
