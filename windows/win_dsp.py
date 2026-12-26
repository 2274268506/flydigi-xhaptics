# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded 1 kHz actuator data from the Moonlight decoder. No playback capture."""
import struct
import time

from dsp_content import ContentFilter
from dsp_mix_policy import POLICIES
from native_rumble import NativeRumbleFeed
from safety_limits import SAMPLE_CAP
from haptic_quality import shape_sample
from voice_gate import gate_for_profile

HEADER = struct.Struct('<4sBBHIIQ')
MIXES = ('off', *POLICIES)
MAX_AGE_NS = 100_000_000
SILENCE = (0., 0.)


def scale(pairs, gain, shaping='hard'):
    def limited(value):
        if shaping == 'soft':
            return shape_sample(value * gain, mode='soft')
        return max(-SAMPLE_CAP, min(SAMPLE_CAP, value * gain))
    return [(limited(l), limited(r)) for l, r in pairs]


class DspFeed:
    def __init__(self, gain, content, mix, *, options=None):
        options = options or {}
        self.shaping = options.get('shaping', 'hard')
        self.grip_output = options.get('grip_output', True)
        self.trigger_output = options.get('trigger_output', True)
        self.rumble_trigger = options.get('rumble_trigger', True)
        self.voice_profile = options.get('voice_profile') if options.get('voice_vad') else None
        if mix not in MIXES:
            raise ValueError('无效的 DSP 混合方式')
        self.gain, self.content, self.mix = gain, content, mix
        self.received = self.taken = self.underruns = self.dropped = 0
        self.seq = None
        self.interruptions = 0
        self.max_ready = 48
        self.reset_mapping()

    def reset_mapping(self):
        self.voice_gate = gate_for_profile(self.voice_profile) if self.voice_profile else None
        self.voice_gain = 1.
        self.ready = []
        self.stamps = []
        self.last = None
        self.padding = 0
        self.grips = ContentFilter(self.content)
        self.triggers = ContentFilter(self.content)
        self.mixer = NativeRumbleFeed(mode='overlay', native_gain=self.gain,
                                      mix_policy=self.mix if self.mix != 'off' else 'overlay')
        self.native_until = 0
        self.block = self.trigger_input = []

    def push(self, raw, pid, player, now):
        if len(raw) < HEADER.size:
            return False
        magic, version, slot, count, sender, seq, stamp = HEADER.unpack_from(raw)
        if ((magic, version, slot, sender) != (b'XHDA', 1, player, pid)
                or not 1 <= count <= 120 or len(raw) != HEADER.size + count * 4
                or not 0 <= now - stamp <= MAX_AGE_NS
                or (self.last is not None and stamp < self.last)
                or (self.seq is not None and not 0 < (seq-self.seq) % 2**32 < 2**31)):
            return False
        self.seq = seq
        self.enqueue([(l/32768., r/32768.) for l, r in struct.iter_unpack('<hh', raw[HEADER.size:])], stamp, now)
        return True

    def enqueue(self, samples, stamp, now):
        self.expire(now)
        if self.last is None:
            # Native-only prefill is synthetic. Never queue it ahead of audio.
            self.ready.clear()
        self.last = stamp
        count = len(samples)
        self.stamps.extend([stamp] * count)
        self.received += count
        self.ready.extend(samples)
        if len(self.ready) > self.max_ready:
            self.dropped += len(self.ready) - self.max_ready
            del self.ready[:-self.max_ready]
            del self.stamps[:-self.max_ready]

    def expire(self, now):
        if self.last is None:
            return
        # A newer packet must not extend the lifetime of older queued samples.
        stale = 0
        while stale < len(self.stamps) and now - self.stamps[stale] > MAX_AGE_NS:
            stale += 1
        if stale:
            del self.ready[:stale]
            del self.stamps[:stale]
            self.dropped += stale
        if now - self.last > MAX_AGE_NS:
            self.interruptions += 1
            self.last = None
            self.grips = ContentFilter(self.content)
            self.triggers = ContentFilter(self.content)

    def update(self, now, rumble):
        self.expire(now)
        active = self.mix != 'off' and rumble and now < rumble[2] and any(rumble[:2])
        if active:
            l, r, self.native_until = rumble
            self.mixer.rumble.update(round(l/257), round(r/257), now/1e9)
            if self.last is None and now - self.padding >= 8_000_000:
                self.padding = now
                self.ready.extend([SILENCE]*8)
                del self.ready[:-self.max_ready]
        elif self.native_until:
            self.native_until = 0
            self.mixer.rumble.update(0, 0, now/1e9)
            if self.last is None:
                self.ready.clear()
        if self.last is not None:
            return 'dsp_mix' if active else 'dsp'
        return 'rumble' if active else 'waiting'

    def take(self, count):
        self.expire(time.perf_counter_ns())
        del self.stamps[:count]
        self.block = self.ready[:count]
        del self.ready[:count]
        if len(self.block) < count:
            if self.last is not None:
                self.underruns += 1
            self.block.extend([SILENCE]*(count-len(self.block)))
        self.taken += count
        now = time.perf_counter()
        if self.native_until and now * 1e9 >= self.native_until:
            self.mixer.rumble.update(0, 0, now)
        if self.block and len(self.block[0]) == 4:
            self.trigger_input = [row[2:] if len(row) == 4 else row for row in self.block]
            grips = [row[:2] for row in self.block]
        else:
            self.trigger_input = grips = self.block
        audio = self.grips.process(scale(grips, self.gain, self.shaping)) if self.grip_output else [SILENCE]*count
        mixed = self.mixer.mix(audio, now)
        if self.voice_gate:
            self.voice_gain = self.voice_gate.gain_at(now)
            return [(l*self.voice_gain, r*self.voice_gain) for l, r in mixed]
        return mixed

    def trigger_block(self, gain, multiplier):
        audio = (self.triggers.process(scale(self.trigger_input, gain, self.shaping))
                 if self.trigger_output else [SILENCE]*len(self.trigger_input))
        carriers = self.mixer.last_carrier_pairs
        sides = tuple(any(pair[i] for pair in carriers) for i in range(2))
        if self.mix == 'native_first':
            audio = [(0. if sides[0] else l, 0. if sides[1] else r) for l, r in audio]
        if not self.rumble_trigger:
            pairs, sides = audio, (False, False)
        else:
            pairs = [(l + nl * gain * multiplier, r + nr * gain * multiplier)
                     for (l, r), (nl, nr) in zip(audio, carriers)]
        if self.voice_gate:
            pairs = [(l*self.voice_gain, r*self.voice_gain) for l, r in pairs]
        return pairs, sides

    def diagnostics(self):
        return {'buffer_ms': len(self.stamps), 'interruptions': self.interruptions,
                'underruns': self.underruns}

    def mapping_stats(self):
        return {'content': self.content, 'mix': self.mix, 'discarded': self.dropped,
                'voice_gain': self.voice_gain if self.voice_gate else None,
                'source_blocks': [dict(side) for side in self.mixer.source_blocks],
                'clipped_samples': list(self.mixer.clipped_samples),
                **self.diagnostics()}

    def close(self):
        self.ready.clear()
        self.stamps.clear()
