# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline PCM -> 1 kHz grip mapping with its own gain, independent of DSP gain.

Takes decoded s16le stereo frames (48 kHz), low-pass + decimates to 1 kHz via
convert_haptic_pcm.filter_pairs, scales by pcm_gain and applies the project cap.
PcmFeed is used by the live PCM consumer; this module does not open devices.
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from convert_haptic_pcm import CAP, filter_pairs, _scale_to_output  # noqa: E402
from safety_limits import SAMPLE_CAP  # noqa: E402


SHAPING_MODES = ('hard', 'soft')
KNEE = 2 / 3     # same knee as haptic_quality.shape_sample, as a fraction of the cap


def soft_shape(np, values, cap):
    """Vector form of haptic_quality.shape_sample(..., 'soft'): identity below the knee,
    then a smooth approach to ``cap`` that never exceeds it."""
    knee = cap * KNEE
    width = cap - knee
    magnitude = np.abs(values)
    over = np.maximum(magnitude - knee, 0.0)
    shaped = np.where(magnitude > knee, knee + width * (over / (width + over)), magnitude)
    return np.copysign(np.minimum(cap, shaped), values)


def pcm_to_grip(samples, pcm_gain):
    """Return (pairs, clipped). pcm_gain is a pre-clamp scale in (0, 1]."""
    if isinstance(pcm_gain, bool) or not isinstance(pcm_gain, (int, float)) \
            or not math.isfinite(pcm_gain) or not 0 < pcm_gain <= 1.0:
        raise ValueError('pcm_gain must be finite and within (0, 1.0]')
    return _scale_to_output(filter_pairs(samples), pcm_gain, cap=SAMPLE_CAP)


class PcmStream:
    """Streaming PCM -> 1 kHz grip mapping with carried filter history.

    Output matches pcm_to_grip on the same frames to within floating-point
    rounding (about 1e-16; the offline sequential sum and the vector dot product
    order their additions differently). Frames may arrive in arbitrary chunks.
    The output for centre k needs input up to frame 48k + taps - half - 1, so
    output lags by that many frames; flush() emits the remaining centres with
    the same zero padding as the offline converter at end of stream.
    """

    def __init__(self, pcm_gain, shaping='hard'):
        if isinstance(pcm_gain, bool) or not isinstance(pcm_gain, (int, float)) \
                or not math.isfinite(pcm_gain) or not 0 < pcm_gain <= 1.0:
            raise ValueError('pcm_gain must be finite and within (0, 1.0]')
        if shaping not in SHAPING_MODES:
            raise ValueError('shaping must be hard or soft')
        from convert_haptic_pcm import _fir_kernel
        import numpy as np
        self.np = np
        self.shaping = shaping
        self.shaped = 0                                # samples above the soft knee
        self.gain = float(pcm_gain)
        self.kernel = np.asarray(_fir_kernel(), dtype=np.float64)
        self.taps = len(self.kernel)
        self.half = self.taps // 2
        self.lead = self.taps - self.half - 1
        self.base = 0                                  # global frame index of bl[0]
        self.bl = np.zeros(0, dtype=np.float64)        # left channel from base onward
        self.br = np.zeros(0, dtype=np.float64)        # right channel from base onward
        self.total = 0
        self.next_center = 0
        self.clipped = 0
        self.mapped_pairs = 0

    def _windows(self, centres):
        np = self.np
        offs = np.arange(self.taps) - self.half
        rel = (np.asarray(centres, dtype=np.int64)[:, None] + offs[None, :]) - self.base
        pad = self.taps
        ext_l = np.concatenate([np.zeros(pad), self.bl, np.zeros(pad)])
        ext_r = np.concatenate([np.zeros(pad), self.br, np.zeros(pad)])
        idx = rel + pad
        left = ext_l[idx] @ self.kernel / 32768.0
        right = ext_r[idx] @ self.kernel / 32768.0
        return left, right

    def _emit_many(self, count):
        np = self.np
        if count <= 0:
            return []
        centres = self.next_center + 48 * np.arange(count, dtype=np.int64)
        left, right = self._windows(centres)
        self.next_center += 48 * count
        self.mapped_pairs += count
        shaped_channels = []
        for channel in (left, right):
            scaled = channel * self.gain
            self.clipped += int(np.count_nonzero(np.abs(scaled) > SAMPLE_CAP))
            if self.shaping == 'soft':
                self.shaped += int(np.count_nonzero(np.abs(scaled) > SAMPLE_CAP * KNEE))
                shaped_channels.append(soft_shape(np, scaled, SAMPLE_CAP))
            else:
                shaped_channels.append(np.clip(scaled, -SAMPLE_CAP, SAMPLE_CAP))
        return list(zip(shaped_channels[0].tolist(), shaped_channels[1].tolist()))

    def _trim(self):
        keep_from = self.next_center - self.half
        drop = keep_from - self.base
        if drop > 0:
            self.bl = self.bl[drop:]
            self.br = self.br[drop:]
            self.base += drop

    def push(self, frames):
        """Add frames; return the 1 kHz grip pairs that are now complete."""
        np = self.np
        if frames:
            arr = np.asarray(frames, dtype=np.float64)
            self.bl = np.concatenate([self.bl, arr[:, 0]])
            self.br = np.concatenate([self.br, arr[:, 1]])
            self.total += len(frames)
        ready = self.total - self.lead - self.next_center
        count = max(0, -(-ready // 48)) if ready > 0 else 0
        out = self._emit_many(count)
        self._trim()
        return out

    def flush(self):
        """Emit remaining centres with end-of-stream zero padding."""
        remaining = self.total - self.next_center
        count = max(0, -(-remaining // 48)) if remaining > 0 else 0
        out = self._emit_many(count)
        self._trim()
        return out

    def stats(self):
        """Return bounded mapping and cap/shaping counters for the live run."""
        channel_samples = self.mapped_pairs * 2
        return {'shaping': self.shaping, 'mapped_pairs': self.mapped_pairs,
                'mapped_channel_samples': channel_samples, 'clipped_channel_samples': self.clipped,
                'clip_ratio': round(self.clipped / channel_samples, 6) if channel_samples else None,
                'shaped_channel_samples': self.shaped}


class PcmFeed:
    """Grip sample source with the same take() shape as live_grip.MotorQueue.

    Frames are pushed as they arrive; take(n) returns n 1 kHz pairs, zero-filled
    on underrun and counted. The DSP gain is not an input: only the PCM gain given
    at construction scales the output.
    """

    def __init__(self, pcm_gain, shaping='hard'):
        self.stream = PcmStream(pcm_gain, shaping)
        self.ready = []
        self.underruns = 0
        self.taken = 0
        self.received = 0
        self.max_ready = None
        self.discarded_pairs = 0
        self.mapping_resets = 0
        self._previous_mapping = {key: 0 for key in ('mapped_pairs', 'mapped_channel_samples',
                                                   'clipped_channel_samples', 'shaped_channel_samples')}

    def mapping_stats(self):
        """Lifetime mapping counters, including streams retired on source changes."""
        stats = self.stream.stats()
        for key, total in self._previous_mapping.items():
            stats[key] += total
        samples = stats['mapped_channel_samples']
        stats['clip_ratio'] = round(stats['clipped_channel_samples'] / samples, 6) if samples else None
        stats['mapping_resets'] = self.mapping_resets
        return stats

    def reset_mapping(self):
        """Drop queued samples and filter history without losing lifetime counters."""
        stats = self.stream.stats()
        for key in self._previous_mapping:
            self._previous_mapping[key] += stats[key]
        self.discarded_pairs += len(self.ready)
        self.ready.clear()
        self.stream = PcmStream(self.stream.gain, self.stream.shaping)
        self.mapping_resets += 1

    def push_frames(self, frames):
        self.received += len(frames)
        self.ready.extend(self.stream.push(frames))
        if self.max_ready is not None and len(self.ready) > self.max_ready:
            drop = len(self.ready) - self.max_ready
            del self.ready[:drop]
            self.discarded_pairs += drop

    def close(self):
        """End of stream: release the centres held back for filter look-ahead."""
        self.ready.extend(self.stream.flush())

    def take(self, count=8):
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError('count must be a positive integer')
        if len(self.ready) < count:
            self.underruns += 1
            out = self.ready + [(0.0, 0.0)] * (count - len(self.ready))
            self.ready = []
            self.taken += count
            return out
        out = self.ready[:count]
        del self.ready[:count]
        self.taken += count
        return out


class EnvelopeNormalizer:
    """Opt-in boost for quiet grip passages. Default max_boost=1.0 is a no-op.

    Tracks a per-tick peak envelope with fast attack and slow release. A shared
    stereo gain boosts quiet blocks toward ``target``, bounded by the current
    block peak as well as the envelope to avoid clipping sudden transients.
    Blocks below ``floor`` are not boosted. Loud blocks are never attenuated;
    gain never exceeds ``max_boost`` and output is capped at SAMPLE_CAP.
    """

    def __init__(self, target=0.06, floor=0.002, max_boost=1.0, attack=0.5, release=0.02):
        for name, value in (('target', target), ('floor', floor), ('max_boost', max_boost),
                            ('attack', attack), ('release', release)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(name + ' must be a finite number')
        if not 0 < target <= SAMPLE_CAP:
            raise ValueError('target must be within (0, SAMPLE_CAP]')
        if not 0 <= floor < target:
            raise ValueError('floor must be within [0, target)')
        if not 1.0 <= max_boost <= 16.0:
            raise ValueError('max_boost must be within 1..16')
        if not 0 < attack <= 1 or not 0 < release <= 1:
            raise ValueError('attack and release must be within (0, 1]')
        self.target = float(target)
        self.floor = float(floor)
        self.max_boost = float(max_boost)
        self.attack = float(attack)
        self.release = float(release)
        self.envelope = 0.0
        self.boosted_ticks = 0

    def process(self, pairs):
        peak = max(max(abs(l), abs(r)) for l, r in pairs)
        if peak > self.envelope:
            self.envelope += self.attack * (peak - self.envelope)
        else:
            self.envelope += self.release * (peak - self.envelope)
        if self.max_boost <= 1.0 or peak <= self.floor:
            return list(pairs)
        # The lagging envelope alone can overshoot on the first transient block.
        # Never amplify a block beyond target; leave already-loud peaks intact.
        gain = min(self.max_boost, self.target / max(self.envelope, peak))
        if gain <= 1.0:
            return list(pairs)
        self.boosted_ticks += 1
        return [(max(-SAMPLE_CAP, min(SAMPLE_CAP, l * gain)), max(-SAMPLE_CAP, min(SAMPLE_CAP, r * gain))) for l, r in pairs]
