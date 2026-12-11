# SPDX-License-Identifier: GPL-3.0-or-later
"""Start and stop the direct-mode consumer under the lifecycle gate.

Starting drives the physical grips, so it needs an explicit vibration confirmation
and a fresh preflight pass. The process is created through an injected spawn
function; tests pass a stand-in, and only the PID returned by spawn can be stopped.
"""
import os
import signal

from direct_lifecycle import CONSUMER_READY, RUNNING, STOPPING, IDLE


class ConsumerError(ValueError):
    pass


class DirectConsumer:
    def __init__(self, lifecycle, spawn, guards_fresh, signaller=os.kill):
        """lifecycle: DirectLifecycle; spawn(argv) -> process with .pid and .poll();
        guards_fresh(): returns (ok, reason) from a new preflight, never a cached one;
        signaller(pid, sig): delivers the stop signal (injected so tests never signal a real PID)."""
        self.lifecycle = lifecycle
        self.spawn = spawn
        self.guards_fresh = guards_fresh
        self.signaller = signaller
        self.proc = None

    def start(self, argv, confirm_vibration=False, grant=None):
        # Either a per-call confirmation or a live session grant authorises the start.
        authorised = confirm_vibration is True or (grant is not None and grant.granted is True)
        if not authorised:
            raise ConsumerError('starting the consumer drives the grips; a vibration confirmation or session grant is required')
        if self.lifecycle.phase != CONSUMER_READY:
            raise ConsumerError('consumer may start only from consumer_ready, not %s' % self.lifecycle.phase)
        ok, why = self.guards_fresh()
        if not ok:
            raise ConsumerError('fresh preflight failed: ' + why)
        self.proc = self.spawn(list(argv))
        self.lifecycle.move(RUNNING, 'consumer started pid=%s' % getattr(self.proc, 'pid', None))
        return self.proc.pid

    def stop(self, reason='user stop'):
        """Stop only the process this object started. Never adopts or kills another PID."""
        if self.proc is None:
            raise ConsumerError('no consumer started by this manager')
        self.lifecycle.move(STOPPING, reason)
        if self.proc.poll() is None:
            self.signaller(self.proc.pid, signal.SIGTERM)
        self.proc = None
        self.lifecycle.move(IDLE, 'consumer stopped')
        return True
