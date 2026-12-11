# SPDX-License-Identifier: GPL-3.0-or-later
"""Mix explicit recording-relative rumble events into 1 kHz grip PCM."""
import json
import math
from haptic_pcm_record import MAX_SECONDS


CAP = .06
FIELDS = {'start_ms', 'duration_ms', 'low', 'high'}


def load_timeline(path):
    with path.open('rb') as source:
        raw = source.read(262145)
    if len(raw) > 262144:
        raise ValueError('rumble timeline exceeds 256 KiB')
    return json.loads(raw)


def mix_grips(pairs, events, rumble_gain):
    if type(rumble_gain) not in (int, float) or not 0 <= rumble_gain <= 1:
        raise ValueError('rumble gain must be within 0..1')
    if len(pairs) > MAX_SECONDS * 1000 or not isinstance(events, list) or len(events) > 2000:
        raise ValueError('offline mix is bounded to %d seconds and 2000 events' % MAX_SECONDS)
    previous = -1
    for event in events:
        if (not isinstance(event, dict) or event.keys() != FIELDS
                or any(type(value) is not int for value in event.values())):
            raise ValueError('rumble event requires integer start_ms, duration_ms, low and high')
        start = event['start_ms']
        if (not previous < start < len(pairs) or not 0 <= event['duration_ms'] <= 30000
                or any(not 0 <= event[key] <= 65535 for key in ('low', 'high'))):
            raise ValueError('invalid or unordered rumble event')
        previous = start

    output = []
    next_event = 0
    end = start = 0
    low = high = 0
    clipped = active = 0
    for frame, (left, right) in enumerate(pairs):
        if next_event < len(events) and events[next_event]['start_ms'] == frame:
            event = events[next_event]
            start, end = frame, frame + event['duration_ms']
            low, high = event['low'], event['high']
            next_event += 1
        if frame < end and rumble_gain and (low or high):
            active += 1
            phase = math.tau * (frame - start) / 1000
            amplitude = CAP * rumble_gain / 65535
            left += amplitude * low * math.sin(80 * phase)
            right += amplitude * high * math.sin(160 * phase)
        if not math.isfinite(left) or not math.isfinite(right):
            raise ValueError('nonfinite grip sample')
        clipped += (abs(left) > CAP) + (abs(right) > CAP)
        output.append((max(-CAP, min(CAP, left)), max(-CAP, min(CAP, right))))
    return output, {'rumble_gain': rumble_gain, 'events': len(events), 'rumble_active_frames': active,
                    'clipped_channel_samples': clipped}
