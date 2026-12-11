# SPDX-License-Identifier: GPL-3.0-or-later
"""Byte budget for the observer's events.jsonl.

High-volume PCM kinds may use only ``pcm_share`` of the total budget, so a long
run cannot fill the whole log with PCM packets and drop the rare events that come
later (grip, adaptive trigger, diagnostics). Omissions are counted per kind.
"""
import json

HIGH_VOLUME = frozenset({'pcm_observed', 'pcm_blocked'})


class EventLogBudget:
    def __init__(self, maximum=20 * 1024 * 1024, pcm_share=0.8, max_events=40000):
        if isinstance(maximum, bool) or not isinstance(maximum, int) or maximum <= 0:
            raise ValueError('maximum must be a positive integer')
        if isinstance(pcm_share, bool) or not isinstance(pcm_share, (int, float)) or not 0 < pcm_share <= 1:
            raise ValueError('pcm_share must be within (0, 1]')
        if isinstance(max_events, bool) or not isinstance(max_events, int) or max_events <= 0:
            raise ValueError('max_events must be a positive integer')
        self.maximum = maximum
        self.pcm_limit = int(maximum * pcm_share)
        self.written = 0
        self.max_events = max_events
        self.events_written = 0
        self.omitted = 0
        self.omitted_by_kind = {}

    def admit(self, event):
        """Return the JSON line to write, or None when the budget refuses it."""
        line = json.dumps(event, ensure_ascii=False, allow_nan=False) + '\n'
        size = len(line.encode())
        kind = event.get('kind') or event.get('event') or 'unknown'
        limit = self.pcm_limit if kind in HIGH_VOLUME else self.maximum
        if self.events_written < self.max_events and self.written + size <= limit:
            self.written += size
            self.events_written += 1
            return line
        self.omitted += 1
        self.omitted_by_kind[kind] = self.omitted_by_kind.get(kind, 0) + 1
        return None
