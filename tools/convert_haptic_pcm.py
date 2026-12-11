# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline experimental actuator mapping; never opens or plays on a controller.

Validate recording hash/index/continuity, low-pass350Hz at48kHz then decimate48
to1kHz. Symmetric769tap Hamming FIR with offline zero padding. No normalization,
gain increase, inferred missing data or changes to the physical safety ceiling.
"""
import argparse
import errno
import hashlib
import json
import math
import os
from collections import deque
from pathlib import Path
import stat
import struct

from dynamics import quantized_delta as _quantized_delta
from haptic_pcm_record import MAX_PACKETS, MAX_SECONDS
from offline_grip_mix import load_timeline, mix_grips

CAP = 0.06
FILTER_OVERSHOOT = 1.1
MAX_RAW_BYTES = MAX_SECONDS * 48000 * 4
MAX_INDEX_BYTES = 4 * 1024 * 1024
# Explicit, documented mapping-gain presets. 'content_150033' is content-specific
# (safe only while scenes stay near that session's observed peak).
GAIN_PRESETS = {'legacy': 0.03,
                'universal_safe': round(CAP / FILTER_OVERSHOOT, 4),   # ~0.0545
                'content_150033': 0.0634}


def projected_output(source_peak_norm, gain, cap=CAP):
    if not math.isfinite(source_peak_norm) or source_peak_norm < 0:
        raise ValueError('source peak norm must be finite and nonnegative')
    out = gain * source_peak_norm
    delta = int(math.floor((min(out, 1.0) + 1.0) * 127.5 + 0.5)) - 128
    return {'gain': round(gain, 4), 'projected_output_peak': round(min(out, cap), 4),
            'ratio_of_cap': round(out / cap, 3), 'quantized_delta': delta,
            'clamped': out > cap}





def quantization_stats(pairs, cap=CAP):
    """Quantization/level usage of a mapped 1kHz float output (both channels)."""
    deltas = []
    clipped = 0
    peak = 0.0
    for left, right in pairs:
        for value in (left, right):
            peak = max(peak, abs(value))
            if abs(value) >= cap:
                clipped += 1
            deltas.append(_quantized_delta(value))
    neutral = sum(1 for d in deltas if d == 0)
    count = len(deltas) or 1
    return {'channel_samples': len(deltas), 'levels_used': len(set(deltas)),
            'neutral_ratio': round(neutral / count, 4),
            'at_cap_samples': clipped, 'peak': round(peak, 4)}


class _PresetAccumulator:
    """Constant-memory per-preset statistics for one shared filter pass."""

    def __init__(self, gain, cap):
        self.gain = gain
        self.cap = cap
        self.clipped = 0
        self.peak = 0.0
        self.channel_samples = 0
        self.neutral = 0
        self.levels = set()
        self.at_cap = 0

    def add(self, left, right):
        for value in (left * self.gain, right * self.gain):
            self.clipped += abs(value) > CAP
            value = max(-CAP, min(CAP, value))
            self.peak = max(self.peak, abs(value))
            self.at_cap += abs(value) >= self.cap
            delta = _quantized_delta(value)
            self.neutral += delta == 0
            self.levels.add(delta)
            self.channel_samples += 1

    def report(self):
        count = self.channel_samples or 1
        return {'clipped_channel_samples': self.clipped,
                'output_peak': self.peak,
                'quantization': {'channel_samples': self.channel_samples,
                                 'levels_used': len(self.levels),
                                 'neutral_ratio': round(self.neutral / count, 4),
                                 'at_cap_samples': self.at_cap,
                                 'peak': round(self.peak, 4)}}


def compress_rms(pairs, target_rms=0.02, cap=CAP):
    """Raise RMS toward a target then soft-limit to cap (reduces crest factor).

    Peak-limited gain leaves a high-crest source nearly silent at 1kHz/0.06;
    this explicit opt-in compressor lifts the body while the soft knee holds
    peaks. It changes dynamics/character; not fidelity to DualSense.
    """
    if not math.isfinite(target_rms) or not 0 < target_rms <= CAP:
        raise ValueError('target_rms must be within (0,0.06]')
    total = len(pairs) * 2
    if not total:
        raise ValueError('cannot compress an empty signal')
    sumsq = sum(l * l + r * r for l, r in pairs)
    source_rms = math.sqrt(sumsq / total)
    if source_rms <= 1e-9:
        raise ValueError('signal is silent; nothing to compress')
    gain = target_rms / source_rms
    knee = cap * (2 / 3)
    out = []
    limited = 0
    for l, r in pairs:
        pair = []
        for value in (l, r):
            scaled = value * gain
            magnitude = abs(scaled)
            if magnitude <= knee:
                shaped = scaled
            else:
                width = cap - knee
                shaped = math.copysign(knee + width * ((magnitude - knee) / (width + magnitude - knee)), scaled)
                limited += 1
            pair.append(max(-cap, min(cap, shaped)))
        out.append((pair[0], pair[1]))
    out_sumsq = sum(l * l + r * r for l, r in out)
    return out, {'target_rms': target_rms, 'source_rms': round(source_rms, 4),
                 'output_rms': round(math.sqrt(out_sumsq / total), 4),
                 'applied_gain': round(gain, 3), 'soft_limited_samples': limited,
                 'cap': cap, 'policy': 'RMS-target compression + soft knee; changes texture, not fidelity'}


def compare_presets(samples, presets=None, cap=CAP):
    """Map one recording under each named preset and compare usage/clipping."""
    presets = presets or GAIN_PRESETS
    cap = float(cap)
    source = source_stats(samples)
    source_peak = max(source['left']['peak'], source['right']['peak'])
    accumulators = {name: _PresetAccumulator(gain, cap) for name, gain in presets.items()}
    filtered = filter_stream(samples, len(samples)) if not isinstance(samples, list) else filter_pairs(samples)
    for left, right in filtered:
        for accumulator in accumulators.values():
            accumulator.add(left, right)
    table = {}
    for name, gain in presets.items():
        result = accumulators[name].report()
        table[name] = {'gain': round(gain, 4),
                       'projection': projected_output(source_peak, gain),
                       **result}
    return {'source_peak_norm': round(source_peak, 6), 'presets': table,
            'classification': 'offline multi-preset comparison; synthetic or saved recording; no playback'}


def recommend_preset(samples, cap=CAP, presets=None):
    """Pick the highest-usage preset that does not clip this recording.

    If every preset clips (source louder than the margin allows), keep the
    least-clipping choice and flag it explicitly instead of hiding the risk.
    """
    comparison = compare_presets(samples, presets=presets, cap=cap)
    table = comparison['presets']
    zero = {name: row for name, row in table.items() if row['clipped_channel_samples'] == 0}
    pool = zero or table
    name, row = max(pool.items(),
                    key=lambda kv: (kv[1]['quantization']['levels_used'], kv[1]['gain']))
    return {'source_peak_norm': comparison['source_peak_norm'],
            'recommended_preset': name,
            'recommended_gain': row['gain'],
            'projection': row['projection'],
            'quantization': row['quantization'],
            'clipped_channel_samples': row['clipped_channel_samples'],
            'all_presets_clip': not zero,
            'warning': None if zero else
            'source exceeds the safe margin for every preset; the recommended choice still clips. '
            'Lower the converter gain or trim peaks; do not play this mapping as-is.',
            'comparison': table,
            'classification': 'offline recommendation from this recording only; no playback/feel claim'}


def source_stats(samples):
    """Per-channel source-domain peak/RMS/DC at 48kHz, in normalized sample units."""
    count = 0
    sums = [0.0, 0.0]
    sumsq = [0.0, 0.0]
    peaks = [0.0, 0.0]
    for pair in samples:
        count += 1
        for index in (0, 1):
            value = pair[index] / 32768
            sums[index] += value
            sumsq[index] += value * value
            peaks[index] = max(peaks[index], abs(value))
    if not count:
        raise ValueError('recording contains no frames')
    out = {}
    for index, name in enumerate(('left', 'right')):
        mean = sums[index] / count
        rms = math.sqrt(sumsq[index] / count)
        out[name] = {'peak': round(peaks[index], 6), 'rms': round(rms, 6),
                     'mean_dc': round(mean, 6), 'mean_dc_int16': round(mean * 32768, 1)}
    return {'rate_in': 48000, 'frames': count, 'seconds': round(count / 48000, 3), **out}


def _read_bounded_file(path, maximum, description):
    """Read a regular file without following symlinks or exceeding its budget."""
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError(description)
        data = source.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError(description)
    return data


def _hash_bounded_file(path, maximum, description):
    """Hash a regular file in bounded chunks without retaining its contents."""
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError(description)
        digest = hashlib.sha256()
        size = 0
        while True:
            block = os.read(fd, 1024 * 1024)
            if not block:
                break
            size += len(block)
            if size > maximum:
                raise ValueError(description)
            digest.update(block)
        if size != info.st_size:
            raise ValueError('recording changed while being read')
        return size, digest.hexdigest()
    finally:
        os.close(fd)


class RecordingSource:
    """Re-iterable, bounded decoder for validated raw PCM without a sample list."""

    def __init__(self, path, index):
        self.path = Path(path)
        self.index = index
        self.frames = index['frames']

    def __len__(self):
        return self.frames

    def __iter__(self):
        flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(self.path / 'haptics.s16le', flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size != self.index['bytes']:
                raise ValueError('recording changed while being decoded')
            digest = hashlib.sha256()
            remainder = b''
            count = 0
            byte_count = 0
            while True:
                block = os.read(fd, 1024 * 1024)
                if not block:
                    break
                byte_count += len(block)
                if byte_count > self.index['bytes']:
                    raise ValueError('recording changed while being decoded')
                digest.update(block)
                block = remainder + block
                usable = len(block) - (len(block) % 4)
                if usable:
                    for pair in struct.iter_unpack('<hh', block[:usable]):
                        count += 1
                        yield pair
                remainder = block[usable:]
            if (remainder or count != self.frames or byte_count != self.index['bytes']
                    or digest.hexdigest() != self.index['sha256']):
                raise ValueError('recording changed while being decoded')
        finally:
            os.close(fd)


def make_sample(directory, seconds=1, freq=80, amplitude=.3):
    """Write a synthetic *valid* recording dir for offline dry-runs (no devices)."""
    import os
    from haptic_pcm_record import PcmRecorder, HEADER
    if type(seconds) is not int or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError('sample seconds must be 1..%d' % MAX_SECONDS)
    if not math.isfinite(freq) or not 1 <= freq <= 350:
        raise ValueError('sample frequency must be within 1..350 Hz (below the anti-alias band)')
    if not math.isfinite(amplitude) or not 0 < amplitude <= 1:
        raise ValueError('sample amplitude must be within (0,1]')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    pid = 1
    uid = os.getuid()
    recorder = PcmRecorder(directory, seconds)
    total = seconds * 48000
    sequence = 0
    sent = 0
    stamp = 1_000_000_000
    try:
        while sent < total:
            frames = min(240, total - sent)
            payload = bytearray()
            for i in range(frames):
                t = (sent + i) / 48000
                left = round(32768 * amplitude * math.sin(2 * math.pi * freq * t))
                right = round(32768 * amplitude * 0.5 * math.sin(2 * math.pi * freq * t + math.pi / 2))
                left = max(-32768, min(32767, left))
                right = max(-32768, min(32767, right))
                payload += struct.pack('<hh', left, right)
            raw = HEADER.pack(b'XHPC', 1, 0, frames, pid, sequence, 1, stamp) + bytes(payload)
            recorder.add(raw, uid, pid, 0, stamp + 1_000_000)
            sent += frames
            sequence += 1
            stamp += frames * 1000
    finally:
        recorder.close()
    return directory


def _validate_recording(directory, include_raw):
    directory = Path(directory)
    index_path = directory / 'haptics-index.json'
    raw_path = directory / 'haptics.s16le'
    bounded_error = 'recording exceeds bounded %d-second format' % MAX_SECONDS
    try:
        index_bytes = _read_bounded_file(index_path, MAX_INDEX_BYTES, bounded_error)
        raw = _read_bounded_file(raw_path, MAX_RAW_BYTES, bounded_error) if include_raw else None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError('recording symlinks refused') from exc
        raise
    index = json.loads(index_bytes)
    if not isinstance(index, dict):
        raise ValueError('invalid recording index')
    packets = index.get('packet_index', [])
    if not isinstance(packets, list) or not packets or len(packets) > MAX_PACKETS:
        raise ValueError('missing/oversized packet index')
    limit_seconds = index.get('limit_seconds')
    byte_count = index.get('bytes')
    frame_count = index.get('frames')
    packet_count = index.get('packets')
    sample_seconds = index.get('sample_seconds')
    if (type(index.get('rate')) is not int or index.get('rate') != 48000
        or type(index.get('channels')) is not int or index.get('channels') != 2 or index.get('format') != 's16le'
        or type(byte_count) is not int or not 0 < byte_count <= MAX_RAW_BYTES or byte_count % 4
        or (include_raw and (not raw or len(raw) % 4 or byte_count != len(raw)))
        or type(frame_count) is not int or frame_count != byte_count // 4
        or type(limit_seconds) is not int or not 1 <= limit_seconds <= MAX_SECONDS
        or frame_count > limit_seconds * 48000
        or type(packet_count) is not int or packet_count != len(packets)
        or isinstance(sample_seconds, bool) or not isinstance(sample_seconds, (int, float))
        or not math.isfinite(sample_seconds) or sample_seconds != frame_count / 48000
        or index.get('gaps') != []
        or index.get('continuous_sequences') is not True):
        raise ValueError('invalid, corrupted or discontinuous PCM recording')
    raw_size, raw_sha256 = _hash_bounded_file(raw_path, MAX_RAW_BYTES, bounded_error)
    if raw_size != byte_count or raw_sha256 != index.get('sha256'):
        raise ValueError('invalid, corrupted or discontinuous PCM recording')
    offset=0;previous=None;owner=None;first_stamp=None
    for packet in packets:
        if not isinstance(packet, dict):
            raise ValueError('invalid packet index')
        frames=packet.get('frames');sequence=packet.get('pcm_sequence');stamp=packet.get('monotonic_ns')
        if (type(frames) is not int or not 1<=frames<=240 or type(packet.get('offset_frames')) is not int
            or packet.get('offset_frames')!=offset
            or type(sequence) is not int or not 0<=sequence<2**32 or type(stamp) is not int or stamp<=0):
            raise ValueError('invalid packet index')
        current=(packet.get('pid'),packet.get('player'),packet.get('slot_generation'))
        if (type(current[0]) is not int or not 0<current[0]<2**31 or
            type(current[1]) is not int or not 0<=current[1]<=15 or
            type(current[2]) is not int or not 0<current[2]<2**64):
            raise ValueError('invalid recording sender or generation')
        if owner is not None and owner!=current:raise ValueError('connection generation changed')
        if first_stamp is None:
            first_stamp = stamp
        if stamp - first_stamp >= limit_seconds * 1_000_000_000:
            raise ValueError('recording timestamp span exceeds its bounded duration')
        if previous and ((sequence-previous['pcm_sequence'])&0xffffffff!=1 or stamp<previous['monotonic_ns']
                         or stamp-previous['monotonic_ns']>250_000_000):
            raise ValueError('gap or nonmonotonic recording; do not concatenate for playback')
        owner=current;previous=packet;offset+=frames
    if offset != frame_count:
        raise ValueError('packet index does not cover samples')
    return directory, index, raw


def load_recording(directory):
    """Load a validated recording into a list for compatibility and small tests."""
    directory, index, raw = _validate_recording(directory, include_raw=True)
    return list(struct.iter_unpack('<hh', raw)), index


def load_recording_source(directory):
    """Validate a recording and return a re-iterable source without raw PCM retention."""
    directory, index, _ = _validate_recording(directory, include_raw=False)
    return RecordingSource(directory, index), index


_KERNEL = None


def _fir_kernel(taps=769, cutoff=350/48000):
    global _KERNEL
    if _KERNEL is None:
        half = taps // 2
        kernel = []
        for i in range(taps):
            n = i - half
            sinc = 2 * cutoff if n == 0 else math.sin(2 * math.pi * cutoff * n) / (math.pi * n)
            kernel.append(sinc * (.54 - .46 * math.cos(2 * math.pi * i / (taps - 1))))
        total = sum(kernel)
        _KERNEL = [v / total for v in kernel]
    return _KERNEL


def filter_pairs(samples):
    """Low-pass + decimate to 1 kHz BEFORE gain. Independent of any preset.

    Zero padding is materialised once per channel so the inner loop has no
    per-tap bounds branch. Accumulation order is identical to the original
    per-tap version, so the output is bit-for-bit the same.
    """
    kernel = _fir_kernel()
    half = len(kernel) // 2
    taps = len(kernel)
    count = len(samples)
    tail = taps - half
    left = [0.0] * half + [s[0] for s in samples] + [0.0] * tail
    right = [0.0] * half + [s[1] for s in samples] + [0.0] * tail
    filtered = []
    for center in range(0, count, 48):
        lv = 0.0
        rv = 0.0
        for i, weight in enumerate(kernel):
            lv += weight * left[center + i]
            rv += weight * right[center + i]
        filtered.append((lv / 32768.0, rv / 32768.0))
    return filtered


def filter_stream(samples, count):
    """Filter a re-iterable PCM source with a bounded 769-frame window."""
    if type(count) is not int or count < 1:
        raise ValueError('filter frame count must be a positive integer')
    kernel = _fir_kernel()
    half = len(kernel) // 2
    source = iter(samples)
    window = deque([(0, 0)] * half)
    actual = 0
    for _ in range(min(half + 1, count)):
        window.append(next(source))
        actual += 1
    centres = range(0, count, 48)
    for center in centres:
        while len(window) < len(kernel):
            window.append((0, 0))
        lv = 0.0
        rv = 0.0
        for (left, right), weight in zip(window, kernel):
            lv += weight * left
            rv += weight * right
        yield (lv / 32768.0, rv / 32768.0)
        advance = min(48, len(window))
        for _ in range(advance):
            window.popleft()
        for _ in range(advance):
            if actual < count:
                window.append(next(source))
                actual += 1
            else:
                window.append((0, 0))
    if next(source, None) is not None:
        raise ValueError('recording source contains extra frames')
    if actual != count:
        raise ValueError('recording source frame count changed while filtering')


def _scale_to_output(filtered, gain, cap=CAP):
    output = []
    clipped = 0
    for left, right in filtered:
        scaled_left = left * gain
        scaled_right = right * gain
        clipped += abs(scaled_left) > cap
        clipped += abs(scaled_right) > cap
        output.append((max(-cap, min(cap, scaled_left)), max(-cap, min(cap, scaled_right))))
    return output, clipped


def resample(samples, gain=.03):
    # gain is a PRE-clamp scale factor. Output is always hard-clamped to cap0.06.
    if isinstance(gain, bool) or not math.isfinite(gain) or not 0 < gain <= 1.0:
        raise ValueError('gain must be within (0,1.0] (a scale factor before hard cap0.06)')
    output, clipped = _scale_to_output(filter_pairs(samples), gain)
    return output, {'rate_in': 48000, 'rate_out': 1000, 'channels': 2, 'fir_taps': 769, 'lowpass_hz': 350,
                    'gain': gain, 'clipped_channel_samples': clipped, 'output_frames': len(output),
                    'output_peak': max((abs(v) for pair in output for v in pair), default=0),
                    'edge_padding': 'offline zero padding; waveform-edge effects not physical acceptance'}


def resample_source(samples, count, gain=.03):
    """Map a re-iterable source while retaining only the 1 kHz output."""
    if isinstance(gain, bool) or not math.isfinite(gain) or not 0 < gain <= 1.0:
        raise ValueError('gain must be within (0,1.0] (a scale factor before hard cap0.06)')
    output, clipped = _scale_to_output(filter_stream(samples, count), gain)
    return output, {'rate_in': 48000, 'rate_out': 1000, 'channels': 2, 'fir_taps': 769, 'lowpass_hz': 350,
                    'gain': gain, 'clipped_channel_samples': clipped,
                    'output_frames': len(output),
                    'output_peak': max((abs(v) for pair in output for v in pair), default=0),
                    'edge_padding': 'offline zero padding; waveform-edge effects not physical acceptance'}


def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('--recording',type=Path,help='Existing recording directory to convert/verify')
    parser.add_argument('--out',type=Path,help='New output directory; existing paths refused (omit with --verify-only)')
    parser.add_argument('--gain',type=float,default=None,
                        help='Explicit pre-clamp scale factor in (0,1.0]; default legacy 0.03 if neither gain nor preset given')
    parser.add_argument('--gain-preset',choices=sorted(GAIN_PRESETS),
                        help='Named gain preset: legacy0.03 / universal_safe~0.0545 / content_150033 0.0634')
    parser.add_argument('--rms-target',type=float,default=None,
                        help='Opt-in compression: raise output RMS toward this value (0..0.06] then soft-limit; changes texture')
    parser.add_argument('--rumble-timeline', type=Path, help='Explicit recording-relative rumble JSON array')
    parser.add_argument('--rumble-gain', type=float, help='Independent rumble gain in [0,1]; required with timeline')
    parser.add_argument('--verify-only',action='store_true',
                        help='Validate and report source/mapped metrics without writing output')
    parser.add_argument('--compare-presets',action='store_true',
                        help='Map under all gain presets and print a peak/clip/level comparison; writes nothing')
    parser.add_argument('--recommend',action='store_true',
                        help='Pick the highest-usage non-clipping preset for this recording; writes nothing')
    parser.add_argument('--make-sample',type=Path,
                        help='Write a synthetic valid recording dir for offline dry-run (no devices)')
    parser.add_argument('--sample-seconds',type=int,default=1)
    parser.add_argument('--sample-freq',type=float,default=80)
    args=parser.parse_args()
    if (args.rumble_timeline is None) != (args.rumble_gain is None):
        parser.error('--rumble-timeline and --rumble-gain are required together')
    if args.rumble_timeline and (args.compare_presets or args.recommend or args.make_sample):
        parser.error('rumble timeline is only supported for conversion or --verify-only')
    if args.make_sample:
        path=make_sample(args.make_sample,args.sample_seconds,args.sample_freq)
        print(json.dumps({'event':'synthetic_sample_written','path':str(path),
                          'note':'synthetic actuator PCM, not real game data'},indent=2))
        return
    if not args.recording:
        parser.error('--recording is required unless --make-sample is used')
    if args.compare_presets or args.recommend:
        samples, index = load_recording_source(args.recording)
        if args.recommend:
            result = recommend_preset(samples)
        else:
            result = compare_presets(samples)
        result['source_sha256'] = index['sha256']
        print(json.dumps(result, indent=2))
        return
    if not args.verify_only and not args.out:
        parser.error('--out is required unless --verify-only or --make-sample is used')
    if args.gain is not None and args.gain_preset is not None:
        parser.error('use either --gain or --gain-preset, not both')
    if args.gain_preset is not None:
        gain=GAIN_PRESETS[args.gain_preset];preset=args.gain_preset
    elif args.gain is not None:
        gain=args.gain;preset='custom'
    else:
        gain=GAIN_PRESETS['legacy'];preset='legacy-default'
    samples,index=load_recording_source(args.recording)
    source=source_stats(samples)
    source_peak=max(source['left']['peak'],source['right']['peak'])
    projection=projected_output(source_peak,gain)
    pairs,metrics=resample_source(samples, len(samples), gain)
    compression=None
    if args.rms_target is not None:
        pairs,compression=compress_rms(pairs,args.rms_target)
        metrics['pre_compression_clipped_channel_samples'] = metrics['clipped_channel_samples']
        metrics['clipped_channel_samples'] = 0  # Soft limiting is reported separately.
    if args.rumble_timeline:
        try:
            pairs, mix = mix_grips(pairs, load_timeline(args.rumble_timeline), args.rumble_gain)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        metrics['pcm_stage_clipped_channel_samples'] = metrics['clipped_channel_samples']
        metrics['clipped_channel_samples'] = mix['clipped_channel_samples']
        metrics['rumble_mix'] = mix
    metrics['output_peak'] = max((abs(v) for pair in pairs for v in pair), default=0)
    gain_info={'gain':round(gain,4),'gain_preset':preset,'source_peak_norm':round(source_peak,6),
               'projection':projection,'compression':compression}
    if args.verify_only:
        report={'classification':'offline verification only; nothing written or played',
                'source_sha256':index['sha256'],'source_stats':source,'mapping_preview':metrics,
                'gain':gain_info,'gaps':index.get('gaps'),
                'limits':['verify does not write waveform files or open a controller']}
        print(json.dumps(report,indent=2))
        return
    args.out.mkdir(parents=True,exist_ok=False,mode=0o700)
    raw=b''.join(struct.pack('<ff',*pair) for pair in pairs)
    (args.out/'motor-1khz.f32le').write_bytes(raw)
    report={'classification':'offline experimental mapping only; no physical output or quality acceptance',
            'source_sha256':index['sha256'],'output_sha256':hashlib.sha256(raw).hexdigest(),
            'source_stats':source,**metrics,'gain':gain_info,'limits':[
                'fixed low-pass is not calibrated to APEX actuator frequency response',
                'no DC removal or adaptive normalization; source mean_dc is reported but not subtracted',
                'gain is a pre-clamp scale factor; output is always hard-clamped to cap0.06',
                'content_150033 is only safe while scenes stay near that observed peak',
                'raw packet continuity not wall-clock synchronization',
                'recording may be longer than the existing6.5s file probe; no automatic playback']}
    (args.out/'mapping.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2))


if __name__=='__main__':main()
