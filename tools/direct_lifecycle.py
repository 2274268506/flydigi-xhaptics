# SPDX-License-Identifier: GPL-3.0-or-later
"""Lifecycle state machine for direct PCM mode. Pure logic: no process, socket or device.

Order: prepare the forward socket, have the consumer bind it, then let Moonlight
connect. Every transition checks its preconditions; illegal transitions are refused
so the page can show why. Phase names follow runtime_manager where they overlap.
"""

IDLE = 'idle'
PREPARED = 'prepared'           # forward socket path reserved, nothing bound yet
CONSUMER_READY = 'consumer_ready'  # consumer bound the socket and passed the output checks
RUNNING = 'running'             # consumer is driving the grips
STOPPING = 'stopping'
ERROR = 'error'

# Allowed transitions. Anything else is refused.
TRANSITIONS = {
    IDLE: {PREPARED},
    PREPARED: {CONSUMER_READY, IDLE, ERROR},
    CONSUMER_READY: {RUNNING, STOPPING, ERROR},
    RUNNING: {STOPPING, ERROR},
    STOPPING: {IDLE, ERROR},
    ERROR: {IDLE},
}


class LifecycleError(ValueError):
    pass


class DirectLifecycle:
    def __init__(self, guards=None):
        # guards maps a target phase to a zero-argument callable returning (ok, reason).
        # Phases without a guard need no read-only evidence.
        self.phase = IDLE
        self.history = []
        self.guards = dict(guards or {})

    def move(self, target, reason=''):
        if target not in TRANSITIONS.get(self.phase, set()):
            raise LifecycleError('cannot go from %s to %s' % (self.phase, target))
        guard = self.guards.get(target)
        if guard is not None:
            ok, why = guard()
            if not ok:
                raise LifecycleError('precondition for %s not met: %s' % (target, why))
        self.history.append((self.phase, target, reason))
        self.phase = target
        return self.phase

    def can(self, target):
        return target in TRANSITIONS.get(self.phase, set())

    def status(self):
        return {'phase': self.phase, 'history': list(self.history[-20:])}
