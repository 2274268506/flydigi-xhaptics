#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Heuristic voice-activity probability from mono f32 audio.

This is a prototype, not a trained VAD: it estimates a speech-band energy ratio
and zero-crossing rate and maps them to pVoice in 0..1. It is honest about its
limits and is intended to feed tools/voice_gate.py, whose vendor curve does the
actual attenuation. Pure and synthetic-testable.
"""
import math
import struct

SILENCE_FLOOR = 1e-4
LEVEL_FULL = 0.3
ZCR_MIN = 0.004
ZCR_MAX = 0.30
BAND_CENTER_HZ = 1500.0
BAND_Q = 0.7
VOICE_PROFILES = ('balanced', 'moderate', 'strong')


def validate_sample_rate(sample_rate):
    if (isinstance(sample_rate, bool) or not isinstance(sample_rate, int)
            or not 8000 <= sample_rate <= 192000):
        raise ValueError('sample_rate must be an integer within 8000..192000')


def _clamp(value):
    return 0.0 if value < 0 else (1.0 if value > 1 else value)


def rms(samples):
    if not samples:
        return 0.0
    if any(not math.isfinite(s) for s in samples):
        raise ValueError('Audio samples must be finite')
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def zero_crossing_rate(samples):
    if len(samples) < 2:
        return 0.0
    crossings = sum(1 for a, b in zip(samples, samples[1:]) if (a < 0) != (b < 0))
    return crossings / (len(samples) - 1)


def bandpass(samples, sample_rate, center_hz=BAND_CENTER_HZ, q=BAND_Q):
    """Apply a single RBJ bandpass; returns the filtered (AC) samples."""
    validate_sample_rate(sample_rate)
    if not math.isfinite(center_hz) or not 0 < center_hz < sample_rate / 2 or not math.isfinite(q) or q <= 0:
        raise ValueError('Bandpass center must be below Nyquist and q must be positive')
    w0 = 2.0 * math.pi * center_hz / sample_rate
    alpha = math.sin(w0) / (2.0 * q)
    cos = math.cos(w0)
    b0, b1, b2 = alpha, 0.0, -alpha
    a0, a1, a2 = 1.0 + alpha, -2.0 * cos, 1.0 - alpha
    out = []
    x1 = x2 = y1 = y2 = 0.0
    for x in samples:
        y = (b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2) / a0
        out.append(y)
        x2, x1 = x1, x
        y2, y1 = y1, y
    return out


def speech_probability(samples, sample_rate=48000, profile='balanced'):
    validate_sample_rate(sample_rate)
    if profile not in VOICE_PROFILES:
        raise ValueError('voice profile must be balanced, moderate or strong')
    if len(samples) < 8:
        return 0.0
    total = rms(samples)
    if total < SILENCE_FLOOR:
        return 0.0
    band_rms = rms(bandpass(samples, sample_rate))
    ratio = band_rms / total  # speech concentrates energy in the mid band
    zcr = zero_crossing_rate(samples)
    if profile in ('moderate', 'strong'):
        # Normalize band evidence independently of loudness above a small
        # floor; the legacy linear RMS/0.3 factor rarely reached the gate.
        # This is still an untrained score: music/tones can also pass it.
        band_score = _clamp((ratio - .15) / .55)
        crossing_hz = zcr * sample_rate
        crossing_score = min(_clamp((crossing_hz - 80) / 320),
                             _clamp((16000 - crossing_hz) / 6000))
        level = _clamp(math.log10(max(total, SILENCE_FLOOR) / SILENCE_FLOOR) / math.log10(40))
        return _clamp(band_score * crossing_score * level)
    zcr_factor = _clamp((zcr - ZCR_MIN) / (ZCR_MAX - ZCR_MIN))
    level = _clamp((total - SILENCE_FLOOR) / (LEVEL_FULL - SILENCE_FLOOR))
    # Mid-band presence is the primary cue; ZCR and level are secondary.
    probability = ratio * (0.35 + 0.65 * zcr_factor) * level
    return _clamp(probability)


class VoiceDetector:
    """Stream f32 mono bytes and yield a smoothed pVoice per hop."""

    def __init__(self, sample_rate=48000, hop=480, alpha=0.75, profile='balanced'):
        validate_sample_rate(sample_rate)
        if isinstance(hop, bool) or not isinstance(hop, int) or not 1 <= hop <= sample_rate:
            raise ValueError('hop must be an integer within 1..sample_rate')
        if not math.isfinite(alpha) or not 0 < alpha < 1:
            raise ValueError('alpha must be finite and within (0, 1)')
        if profile not in VOICE_PROFILES:
            raise ValueError('voice profile must be balanced, moderate or strong')
        self.profile = profile
        self.window = []
        self.window_samples = max(hop, round(sample_rate * .03)) if profile != 'balanced' else hop
        self.sample_rate = sample_rate
        self.hop = hop
        self.alpha = alpha
        self.buffer = b''
        self.p_voice = 0.0
        self.hops = 0
        self.p_min = None
        self.p_max = 0.0
        self.above_start_hops = 0
        self.start_threshold = {'balanced': .35, 'moderate': .45, 'strong': .25}[profile]

    def feed(self, data):
        """Append bytes; return the list of pVoice values for completed hops."""
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError('detector feed requires bytes')
        self.buffer += bytes(data)
        results = []
        sample_bytes = 4
        while len(self.buffer) >= self.hop * sample_bytes:
            chunk, self.buffer = self.buffer[:self.hop * sample_bytes], self.buffer[self.hop * sample_bytes:]
            count = self.hop
            samples = [0.0] * count
            for i in range(count):
                samples[i] = struct.unpack_from('<f', chunk, i * sample_bytes)[0]
            # Validate before changing rolling state so a bad window cannot
            # poison later valid audio.
            rms(samples)
            self.window = (self.window + samples)[-self.window_samples:]
            probability = speech_probability(self.window, self.sample_rate, self.profile)
            self.p_voice = self.p_voice * self.alpha + probability * (1.0 - self.alpha)
            self.hops += 1
            self.p_min = self.p_voice if self.p_min is None else min(self.p_min, self.p_voice)
            self.p_max = max(self.p_max, self.p_voice)
            self.above_start_hops += self.p_voice > self.start_threshold
            results.append(self.p_voice)
        return results

    def stats(self):
        return {'sample_rate': self.sample_rate, 'hop': self.hop, 'alpha': self.alpha,
                'profile': self.profile, 'analysis_window_samples': self.window_samples,
                'hops': self.hops, 'p_voice': round(self.p_voice, 4),
                'p_min': self.p_min, 'p_max': self.p_max,
                 'above_p_start_hops': self.above_start_hops,
                 'p_start_threshold': self.start_threshold,
                'classification': 'uncalibrated heuristic score; not a trained speech probability'}
