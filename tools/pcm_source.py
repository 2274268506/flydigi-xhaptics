# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure PCM/ordinary-rumble priority policy. No sockets or device access."""


class SourcePolicy:
    PCM_HOLD_NS = 500_000_000

    def __init__(self):
        self.current = 'waiting'
        self.last_pcm_ns = None
        self.transitions = 0

    def _select(self, source):
        changed = self.current != source
        if changed:
            self.current = source
            self.transitions += 1
        return changed

    def pcm_received(self, now_ns):
        # Payload amplitude is intentionally irrelevant: valid zero PCM wins.
        self.last_pcm_ns = now_ns
        return self._select('pcm')

    def update(self, now_ns, rumble_valid, fallback_enabled):
        if self.last_pcm_ns is not None and now_ns - self.last_pcm_ns <= self.PCM_HOLD_NS:
            return self._select('pcm')
        return self._select('rumble' if rumble_valid and fallback_enabled else 'waiting')
