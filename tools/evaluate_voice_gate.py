#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline heuristic-score/gate evaluation; never captures audio or opens HID.

Use manually labelled PCM16 mono/stereo WAVs, or a synthetic diagnostic sweep.
The labels are supplied by the operator. No speech-classification accuracy is
inferred from a tone/noise fixture or from the attenuation curve alone.
"""
import argparse
import datetime
import hashlib
import json
import math
from pathlib import Path
import random
import statistics
import struct
import wave

from vad import VoiceDetector, validate_sample_rate
from voice_gate import gate_for_profile

ROOT = Path(__file__).resolve().parents[1]


def evaluate_chunks(chunks, sample_rate, label='unlabelled', timeline=False, profile='balanced'):
    detector = VoiceDetector(sample_rate=sample_rate, hop=sample_rate // 100, profile=profile)
    gate = gate_for_profile(profile)
    scores = []
    gains = []
    windows = []
    for data in chunks:
        for score in detector.feed(data):
            at = len(scores) * detector.hop / sample_rate
            gain = gate.apply(score, now=at)
            scores.append(score)
            gains.append(gain)
            if timeline:
                windows.append({'audio_seconds': at, 'heuristic_score': score, 'gate_gain': gain})
    if not scores:
        raise ValueError('No complete analysis window in input')
    ordered = sorted(scores)
    result = {'operator_label': label, 'label_source': 'operator, not algorithm or ground-truth verification',
              'analysis_windows': len(scores), 'hop_samples': detector.hop,
              'analyzed_seconds': len(scores) * detector.hop / sample_rate,
              'partial_tail_bytes_ignored': len(detector.buffer),
              'score': {'min': min(scores), 'median': statistics.median(scores),
                        'p95': ordered[math.ceil(0.95 * len(ordered)) - 1],
                        'max': max(scores), 'mean': statistics.fmean(scores)},
              'gate': {'suppressed_windows': sum(g < 1 for g in gains),
                       'suppressed_fraction': sum(g < 1 for g in gains) / len(gains),
                       'min_gain': min(gains), 'mean_gain': statistics.fmean(gains)},
              'detector_stats': detector.stats(), 'gate_stats': gate.stats()}
    if timeline:
        result['timeline'] = windows
    return result


def evaluate_wav(path, label, max_seconds=30, timeline=False, profile='balanced'):
    if not math.isfinite(max_seconds) or not 0 < max_seconds <= 600:
        raise ValueError('Offline max_seconds must be within (0, 600]')
    with wave.open(str(path), 'rb') as source:
        channels, rate = source.getnchannels(), source.getframerate()
        validate_sample_rate(rate)
        if source.getsampwidth() != 2 or channels not in (1, 2) or source.getcomptype() != 'NONE':
            raise ValueError('Expected uncompressed PCM16 mono/stereo WAV')
        limit = min(source.getnframes(), int(rate * max_seconds))
        def chunks():
            remaining = limit
            while remaining:
                raw = source.readframes(min(remaining, rate // 100))
                if not raw:
                    break
                if len(raw) % (2 * channels):
                    raise ValueError('Truncated PCM16 sample frame')
                pcm = struct.unpack('<' + str(len(raw) // 2) + 'h', raw)
                mono = [sum(pcm[i:i + channels]) / (32768 * channels) for i in range(0, len(pcm), channels)]
                remaining -= len(mono)
                yield struct.pack('<' + str(len(mono)) + 'f', *mono)
        result = evaluate_chunks(chunks(), rate, label, timeline, profile)
        result['input'] = {'path': str(path), 'channels': channels, 'rate': rate,
                           'total_pcm_frames': source.getnframes(), 'requested_frame_limit': limit,
                           'stereo_policy': 'arithmetic mono downmix; opposite-phase cancellation possible'}
    with path.open('rb') as file:
        result['input']['sha256'] = hashlib.file_digest(file, 'sha256').hexdigest()
    return result


def synthetic_cases():
    rate, hop = 48000, 480
    def tone_chunks(frequency, amplitude):
        for offset in range(0, rate * 2, hop):
            samples = [amplitude * math.sin(2 * math.pi * frequency * (offset + i) / rate) for i in range(hop)]
            yield struct.pack('<480f', *samples)
    yield 'silence', [bytes(hop * 4)] * 200
    for frequency in (100, 1000, 1500, 10000):
        for amplitude in (0.03, 0.1, 0.3, 0.9):
            yield f'tone-{frequency}Hz-peak-{amplitude}', tone_chunks(frequency, amplitude)
    rng = random.Random(20261207)
    yield 'seeded-noise-peak-0.2', (struct.pack('<480f', *(rng.uniform(-0.2, 0.2) for _ in range(hop))) for _ in range(200))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wav', type=Path, nargs='?')
    parser.add_argument('--synthetic-suite', action='store_true')
    parser.add_argument('--label', choices=('unlabelled', 'speech', 'music', 'effects', 'synthetic'), default='unlabelled')
    parser.add_argument('--max-seconds', type=float, default=30)
    parser.add_argument('--timeline', action='store_true', help='Save per-window scores/gains; no raw audio')
    parser.add_argument('--voice-profile', choices=('balanced', 'moderate', 'strong'), default='balanced')
    args = parser.parse_args()
    if bool(args.wav) == args.synthetic_suite:
        parser.error('Provide either a WAV path or --synthetic-suite')
    try:
        if args.synthetic_suite:
            results = []
            for name, chunks in synthetic_cases():
                record = evaluate_chunks(chunks, 48000, 'synthetic', args.timeline, args.voice_profile)
                record['case'] = name
                results.append(record)
        else:
            results = [evaluate_wav(args.wav, args.label, args.max_seconds, args.timeline, args.voice_profile)]
    except (ValueError, OSError, wave.Error) as exc:
        parser.error(str(exc))
    report = {'classification': 'offline heuristic/gate evaluation; no audio capture, HID or motor test',
              'speech_accuracy_validated': False, 'human_sensation_validated': False,
              'thresholds_changed': args.voice_profile != 'balanced', 'voice_profile': args.voice_profile,
              'detector': 'uncalibrated band-energy/ZCR heuristic; optional normalized strong profile',
              'limits': 'Operator labels are unverified; synthetic tones/noise cannot establish speech/music accuracy or generalization. No raw audio is copied to evidence.',
              'results': results}
    out = ROOT / 'evidence' / ('voice-offline-eval-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    out.mkdir(parents=True)
    (out / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    print(out)
    for item in results:
        print(item.get('case', item.get('input', {}).get('path')), 'score_max=', round(item['score']['max'], 4),
              'suppressed_fraction=', round(item['gate']['suppressed_fraction'], 4))


if __name__ == '__main__':
    main()
