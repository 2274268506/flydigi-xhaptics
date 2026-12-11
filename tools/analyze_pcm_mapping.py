# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline analysis of PCM-to-grip low-pass candidates; never plays output.

Reads only validated continuous haptics recordings. The report compares FIR
response, saved-content band energy and representative mapped-output changes.
It does not calibrate an actuator or infer subjective quality.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np

from convert_haptic_pcm import CAP, load_recording_source, _fir_kernel

RATE_IN = 48000
RATE_OUT = 1000
DECIMATION = RATE_IN // RATE_OUT
TAPS = 769
DEFAULT_CUTOFFS = (350, 375, 400)
SPECTRUM_CHUNK_FRAMES = 48000
MAP_BLOCK_OUTPUTS = 8192
SOURCE_BANDS = ((0, 80), (80, 150), (150, 250), (250, 300),
                (300, 350), (350, 400), (400, 450), (450, 500),
                (500, 1000), (1000, 4000), (4000, 12000), (12000, 24000))
EDGE_WINDOW_MS = 8


def fir_kernel(cutoff_hz, taps=TAPS):
    if type(cutoff_hz) is not int or not 250 <= cutoff_hz <= 450:
        raise ValueError('cutoff must be an integer in 250..450 Hz')
    if type(taps) is not int or taps < 3 or taps % 2 != 1:
        raise ValueError('tap count must be an odd integer >= 3')
    half = taps // 2
    cutoff = cutoff_hz / RATE_IN
    values = []
    for i in range(taps):
        n = i - half
        sinc = 2 * cutoff if n == 0 else math.sin(2 * math.pi * cutoff * n) / (math.pi * n)
        values.append(sinc * (.54 - .46 * math.cos(2 * math.pi * i / (taps - 1))))
    kernel = np.asarray(values, dtype=np.float64)
    kernel /= kernel.sum()
    return kernel


def response_metrics(kernel, cutoff_hz):
    frequencies = np.fft.rfftfreq(RATE_IN, 1 / RATE_IN)
    magnitude = np.abs(np.fft.rfft(kernel, n=RATE_IN))

    def db(values):
        return 20 * np.log10(np.maximum(values, 1e-15))

    at = {}
    for frequency in (80, 150, 250, 300, 330, 350, 375, 400, 425, 450, 475, 500, 650, 1000):
        at[str(frequency)] = round(float(db(magnitude[frequency])), 2)
    passband = db(magnitude[frequencies <= 250])
    stopband = db(magnitude[frequencies >= 500])
    return {'cutoff_hz': cutoff_hz, 'taps': len(kernel),
            'group_delay_ms': round((len(kernel) - 1) / 2 / 48, 3),
            'passband_0_250_db_min': round(float(passband.min()), 2),
            'passband_0_250_db_max': round(float(passband.max()), 2),
            'stopband_500_24000_db_max': round(float(stopband.max()), 2),
            'magnitude_db_at_hz': at}


def _convolve_centres(block, kernel):
    """FFT convolution matching the centred FIR, excluding block edge padding."""
    n = len(block)
    full_size = n + len(kernel) - 1
    fft_size = 1 << (full_size - 1).bit_length()
    kernel_fft = np.fft.rfft(kernel, fft_size)
    pad = len(kernel) // 2
    output = []
    for channel in range(2):
        values = block[:, channel].astype(np.float64)
        full = np.fft.irfft(np.fft.rfft(values, fft_size) * kernel_fft, fft_size)[:full_size]
        centres = np.arange(0, n, DECIMATION)
        centred = full[centres + pad] / 32768.0
        output.append(centred)
    return np.column_stack(output)


def _convolve_global_centres(data, frame_count, centres, kernel):
    """FFT-convolve requested global input centres, with zero padding only at file ends."""
    if not len(centres):
        return np.zeros((0, 2), dtype=np.float64)
    half = len(kernel) // 2
    first = int(centres[0])
    last = int(centres[-1])
    source_start = max(0, first - half)
    source_end = min(frame_count, last + half + 1)
    block = np.asarray(data[source_start:source_end], dtype=np.float64)
    full_size = len(block) + len(kernel) - 1
    fft_size = 1 << (full_size - 1).bit_length()
    kernel_fft = np.fft.rfft(kernel, fft_size)
    indices = centres - source_start + half
    output = np.empty((len(centres), 2), dtype=np.float64)
    for channel in range(2):
        full = np.fft.irfft(np.fft.rfft(block[:, channel], fft_size) * kernel_fft,
                            fft_size)[:full_size]
        output[:, channel] = full[indices] / 32768.0
    return output


def edge_truncation_metrics(cutoff_hz=350, gain=0.0545):
    """Measure FIR boundary behavior on explicit synthetic truncation fixtures."""
    if isinstance(gain, bool) or not math.isfinite(gain) or not 0 < gain <= 1:
        raise ValueError('gain must be finite and within (0,1]')
    kernel = fir_kernel(cutoff_hz)
    # Same isolated impulse placed at the first, last and an interior source
    # frame. The first/last placement models a signal cut by the recording
    # boundary; it does not claim that such a cut occurred in the game.
    n = RATE_IN
    fixtures = {}
    for name, location in (('first_frame_impulse', 0),
                           ('last_frame_impulse', n - 1),
                           ('interior_impulse', n // 2)):
        block = np.zeros((n, 2), dtype=np.int16)
        block[location, 0] = 32767
        mapped = _convolve_centres(block, kernel) * gain
        mapped = np.clip(mapped, -CAP, CAP)
        fixtures[name] = {'peak': round(float(np.max(np.abs(mapped))), 9),
                          'rms': round(float(np.sqrt(np.mean(mapped * mapped))), 9),
                          'first_8ms_peak': round(float(np.max(np.abs(mapped[:EDGE_WINDOW_MS]))), 9),
                          'last_8ms_peak': round(float(np.max(np.abs(mapped[-EDGE_WINDOW_MS:]))), 9)}
    return {'synthetic_only': True, 'cutoff_hz': cutoff_hz, 'gain': gain,
            'edge_window_ms': EDGE_WINDOW_MS,
            'fixtures': fixtures,
            'interpretation': 'zero-padding boundary response for isolated impulses; not proof of real recording truncation or a motor-level tail'}


def transient_response_metrics(cutoffs=DEFAULT_CUTOFFS, gain=0.0545):
    """Measure pre-ringing and post-stop FIR response on fixed synthetic bursts."""
    if not cutoffs or cutoffs[0] != 350:
        raise ValueError('transient comparison must start with the 350 Hz reference')
    if isinstance(gain, bool) or not math.isfinite(gain) or not 0 < gain <= 1:
        raise ValueError('gain must be finite and within (0,1]')
    n = RATE_IN
    burst_start = 200 * 48
    burst_frames = 20 * 48
    burst_stop = burst_start + burst_frames
    t = np.arange(n, dtype=np.float64) / RATE_IN
    signal = np.zeros((n, 2), dtype=np.float64)
    active = (np.arange(n) >= burst_start) & (np.arange(n) < burst_stop)
    signal[active, 0] = .8 * np.sin(2 * np.pi * 120 * t[active])
    signal[active, 1] = .4 * np.sin(2 * np.pi * 120 * t[active] + math.pi / 3)
    results = {}
    pre_lo, pre_hi = 200 - EDGE_WINDOW_MS, 200
    burst_lo, burst_hi = 200, 220
    post_hi = burst_hi + 16
    for cutoff in cutoffs:
        mapped = _convolve_centres(signal * 32768.0, fir_kernel(cutoff)) * gain
        mapped = np.clip(mapped, -CAP, CAP)
        peak = float(np.max(np.abs(mapped[burst_lo:burst_hi])))
        pre = mapped[pre_lo:pre_hi]
        burst = mapped[burst_lo:burst_hi]
        post = mapped[burst_hi:post_hi]
        threshold = max(peak * .01, 1e-12)
        active_post = np.flatnonzero(np.max(np.abs(post), axis=1) >= threshold)
        results[str(cutoff)] = {
            'burst_peak': round(float(np.max(np.abs(burst))), 9),
            'pre_ringing_peak_8ms': round(float(np.max(np.abs(pre))), 9),
            'pre_ringing_ratio_to_burst_peak': round(float(np.max(np.abs(pre))) / max(peak, 1e-12), 6),
            'post_stop_peak_8ms': round(float(np.max(np.abs(post[:EDGE_WINDOW_MS]))), 9),
            'post_stop_rms_8ms': round(float(np.sqrt(np.mean(np.square(post[:EDGE_WINDOW_MS])))), 9),
            'post_stop_duration_above_1pct_ms': int(active_post[-1] + 1) if len(active_post) else 0,
            'max_abs_sample': round(float(np.max(np.abs(mapped))), 9),
            'clipped_channel_samples': int(np.count_nonzero(np.abs(mapped) >= CAP))}
    return {'synthetic_only': True, 'sample_rate_hz': RATE_IN,
            'burst': {'waveform': '120 Hz sine gated on for 20 ms, left amplitude 0.8, right amplitude 0.4 phase-shifted',
                      'start_ms': 200, 'stop_ms': 220, 'gain': gain},
            'metrics': results,
            'interpretation': 'linear-phase FIR pre-ringing and stop transient only; this is not a motor, perceptual, or real-scene tail measurement'}


def _representative_metrics(raw, cutoffs, gains):
    # Each global output frame is accumulated once; FIR context overlaps only
    # internally, while real recording endpoints retain zero-padding behavior.
    byte_count = Path(raw).stat().st_size
    if byte_count <= 0 or byte_count % 4:
        raise ValueError('representative PCM must contain complete stereo S16 frames')
    data = np.memmap(raw, dtype='<i2', mode='r', shape=(byte_count // 4, 2))
    kernels = {cutoff: fir_kernel(cutoff) for cutoff in cutoffs}
    counters = {cutoff: {gain: {'sum_sq': 0.0, 'peak': 0.0, 'diff_sum': 0.0,
                                'diff_peak': 0.0, 'changed_frames': 0,
                                'clipped_channels': 0, 'frames': 0}
                         for gain in gains} for cutoff in cutoffs}
    output_count = (len(data) + DECIMATION - 1) // DECIMATION
    for out_start in range(0, output_count, MAP_BLOCK_OUTPUTS):
        out_stop = min(output_count, out_start + MAP_BLOCK_OUTPUTS)
        centres = np.arange(out_start, out_stop, dtype=np.int64) * DECIMATION
        mapped = {cutoff: _convolve_global_centres(data, len(data), centres, kernel)
                  for cutoff, kernel in kernels.items()}
        reference = mapped[cutoffs[0]]
        for cutoff in cutoffs:
            values = mapped[cutoff]
            for gain in gains:
                scaled = values * gain
                ref_scaled = reference * gain
                output = np.clip(scaled, -CAP, CAP)
                ref_output = np.clip(ref_scaled, -CAP, CAP)
                diff = np.abs(output - ref_output)
                row = counters[cutoff][gain]
                row['sum_sq'] += float(np.square(output).sum())
                row['peak'] = max(row['peak'], float(np.abs(output).max(initial=0)))
                row['diff_sum'] += float(diff.sum())
                row['diff_peak'] = max(row['diff_peak'], float(diff.max(initial=0)))
                row['changed_frames'] += int(np.count_nonzero(np.max(diff, axis=1) > 1e-4))
                row['clipped_channels'] += int(np.count_nonzero(np.abs(scaled) > CAP))
                row['frames'] += int(output.size)
    result = {}
    for cutoff in cutoffs:
        result[str(cutoff)] = {}
        for gain in gains:
            row = counters[cutoff][gain]
            count = row['frames'] or 1
            result[str(cutoff)][str(gain)] = {
                'rms': round(math.sqrt(row['sum_sq'] / count), 9),
                'peak': round(row['peak'], 9),
                'clipped_channel_samples': row['clipped_channels'],
                'mean_abs_difference_vs_first_cutoff': round(row['diff_sum'] / count, 9),
                'max_abs_difference_vs_first_cutoff': round(row['diff_peak'], 9),
                'frames_changed_over_1e_4': row['changed_frames'],
                'channel_samples': count}
    del data
    return result


def analyze_recordings(directories, representative=None, cutoffs=DEFAULT_CUTOFFS,
                       gains=(0.03, 0.0545)):
    if not cutoffs or cutoffs[0] != 350 or len(set(cutoffs)) != len(cutoffs):
        raise ValueError('cutoff list must be unique and start with the current 350 Hz mapping')
    if not gains or any(isinstance(g, bool) or not math.isfinite(g) or not 0 < g <= 1 for g in gains):
        raise ValueError('gains must be finite values in (0,1]')
    kernels = {cutoff: fir_kernel(cutoff) for cutoff in cutoffs}
    source_bands = np.zeros(len(SOURCE_BANDS), dtype=np.float64)
    windows = 0
    analyzed_frames = 0
    accepted = []
    rejected = []
    representative_path = Path(representative) if representative else None
    for directory in directories:
        try:
            source, index = load_recording_source(directory)
            # Bounded one-second chunks for content-spectrum aggregation.
            chunk = []
            window = np.hanning(RATE_IN)
            frequencies = np.fft.rfftfreq(RATE_IN, 1 / RATE_IN)
            for pair in source:
                chunk.append(pair)
                if len(chunk) == RATE_IN:
                    block = np.asarray(chunk, dtype=np.float64)
                    _accumulate_source_spectrum(block, window, frequencies, source_bands)
                    windows += 1
                    analyzed_frames += len(chunk)
                    chunk.clear()
            if chunk:
                block = np.asarray(chunk, dtype=np.float64)
                tail_window = np.hanning(len(block)) if len(block) > 1 else np.ones(len(block))
                tail_frequencies = np.fft.rfftfreq(len(block), 1 / RATE_IN)
                _accumulate_source_spectrum(block, tail_window, tail_frequencies, source_bands)
                windows += 1
                analyzed_frames += len(chunk)
            accepted.append({'directory': str(directory), 'seconds': index['sample_seconds'],
                             'frames': index['frames'], 'packets': index['packets'],
                             'sha256': index['sha256']})
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            rejected.append({'directory': str(directory), 'reason': str(exc)})

    total = float(source_bands.sum()) or 1.0
    band_share = {f'{low}-{high}Hz': round(float(value / total), 7)
                  for (low, high), value in zip(SOURCE_BANDS, source_bands)}
    representative_metrics = None
    if representative_path:
        # Revalidate immediately before mapping the selected representative.
        _, index = load_recording_source(representative_path)
        representative_metrics = _representative_metrics(
            representative_path / 'haptics.s16le', cutoffs, gains)
        representative_metadata = {'directory': str(representative_path),
                                   'sha256': index['sha256'],
                                   'seconds': index['sample_seconds'],
                                   'method': f'global-centre FFT convolution in output chunks of {MAP_BLOCK_OUTPUTS} frames; every output frame counted once; zero-padding only at true recording endpoints'}
    else:
        representative_metadata = None
    return {
        'classification': 'offline signal analysis only; no new capture, playback, controller access, actuator calibration or subjective claim',
        'current_mapping': {'sample_rate_in_hz': RATE_IN, 'sample_rate_out_hz': RATE_OUT,
                            'decimation': DECIMATION, 'taps': TAPS, 'gain_presets': list(gains),
                            'runtime_default_unchanged': True},
        'analysis_method': {'tool_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                            'map_block_outputs': MAP_BLOCK_OUTPUTS,
                            'source_band_window_frames': RATE_IN,
                            'source_band_window': 'Hann; energy-normalized per window; final partial window included',
                            'representative_frame_accounting': 'each decimated output centre is included exactly once'},
        'cutoff_candidates_hz': list(cutoffs),
        'fir_response': [response_metrics(kernels[c], c) for c in cutoffs],
        'saved_content': {'recordings_accepted': len(accepted), 'recordings_rejected': rejected,
                          'spectrum_windows': windows,
                          'analyzed_frames': analyzed_frames,
                          'complete_one_second_windows': sum(row['frames'] // RATE_IN for row in accepted),
                          'partial_tail_windows_included': True,
                          'total_valid_seconds': round(sum(row['seconds'] for row in accepted), 3),
                          'band_power_fraction': band_share,
                          'interpretation': 'content distribution only; does not measure actuator response or perceptual importance'},
        'representative_recording': representative_metadata,
        'mapped_output_candidates': representative_metrics,
        'edge_truncation': edge_truncation_metrics(),
        'transient_response': transient_response_metrics(cutoffs, gains[1] if len(gains) > 1 else gains[0]),
        'limits': ['no actuator frequency-response calibration',
                   'candidate cutoff changes are analysis only; default remains unchanged',
                   'source band power is not equivalent to perceived texture or motor sensation',
                   'representative mapping uses global centres and counts every output frame once',
                   'synthetic FIR transients do not establish actuator-level pre-ringing or mechanical stop tail']}


def _accumulate_source_spectrum(block, window, frequencies, accumulator):
    block = block.astype(np.float64, copy=False) / 32768.0
    spectrum = np.fft.rfft(block * window[:, None], axis=0)
    power = np.sum(np.abs(spectrum) ** 2, axis=1)
    window_energy = float(np.square(window).sum()) or 1.0
    # Normalize each window by its Hann energy so a short remainder does not
    # receive disproportionate weight simply because it is another FFT block.
    power /= window_energy
    for i, (low, high) in enumerate(SOURCE_BANDS):
        accumulator[i] += power[(frequencies >= low) & (frequencies < high)].sum()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--recording-root', type=Path, default=Path('evidence'),
                        help='Directory containing pcm-observation-* recordings')
    parser.add_argument('--representative', type=Path,
                        default=Path('evidence/pcm-observation-20261209T095308.733897Z-18f8b2156bae'))
    parser.add_argument('--cutoffs', type=int, nargs='+', default=list(DEFAULT_CUTOFFS),
                        help='candidate FIR cutoffs; first value must remain the current 350 Hz reference')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    directories = sorted(path.parent for path in args.recording_root.glob('pcm-observation-*/haptics-index.json'))
    report = analyze_recordings(directories, representative=args.representative,
                                cutoffs=tuple(args.cutoffs))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(args.out)


if __name__ == '__main__':
    main()
