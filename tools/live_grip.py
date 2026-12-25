#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded real PipeWire -> Go DSP -> one physical grip output owner.

Default is capture/DSP only. Hardware requires --run, the verified local
baseline and an explicit acknowledgement that Moonlight rumble is off.
No microphone, automatic stream switching or persistent device configuration writes.
"""
import argparse
from collections import deque
import datetime
import json
import math
import os
from pathlib import Path
import select
import signal
import struct
import subprocess
import sys
import threading
import time

from readonly_snapshot import ROOT
from grip_probe import planned_frames
from motor_transport import LiveTransport, live_report_allowed
from device_output_session import DeviceOutputSession
from pcm_telemetry import pcm_status_snapshot, publish_pcm_status, pcm_status_writer
from session_errors import SessionError
from dsp_content import ContentFilter
from pcm_parameters import TRIGGER_GAIN, RUMBLE_TRIGGER_MULTIPLIER
from pcm_output import deliver_pcm, GRIP_PREFILL
from output_accounting import record_completed_frame
from flydigi import device, gpa6
from controller_selection import open_verified_controller
from native_rumble import NativeRumbleFeed
from trigger_route import MUTE, TriggerRouter, encode as trigger_encode
from safety_limits import SAMPLE_CAP
from pressure_input import PressureReader
from pressure_mix import apply as apply_pressure, gains as pressure_gains, transfer as transfer_pressure
from trigger_mode import TriggerModeSelector, pair_gains
from trigger_curve import TriggerCurve
from trigger_motor import TriggerMotor
from duty_guard import DutyGuard
from dynamics import DynamicsStats
from haptic_quality import shape_sample, MODES as PEAK_SHAPING_MODES
from voice_gate import VoiceGate, gate_for_profile
from audio_sources import parse_nodes
from native_proxy import connect_feedback, require_overlay_available
from output_owner import output_lease
from session_record import validate_tags, atomic_json


TRIGGER_PREFILL = 32


class MotorQueue:
    """Bounded receipt-time queue; timestamps are not PipeWire graph times."""
    def __init__(self, capacity=64, stale_seconds=0.1, peak_shaping='hard'):
        if peak_shaping not in PEAK_SHAPING_MODES:
            raise ValueError('peak shaping must be hard or soft')
        self.peak_shaping = peak_shaping
        self.shaped = 0
        self.output_at_cap = 0
        self.capacity = capacity
        self.stale_seconds = stale_seconds
        self.samples = deque()
        self.tail = b''
        self.received = self.dropped = self.expired = self.underruns = 0
        self.max_depth = 0
        self.source_peak = 0.0
        self.clipped = self.taken = 0
        self.prefill = False
        self.prefill_pruned = 0
        self.prefill_trim = 0

    def push(self, data, now):
        data = self.tail + data
        count = len(data) // 8
        self.tail = data[count * 8:]
        for left, right in struct.iter_unpack('<ff', data[:count * 8]):
            if any(not math.isfinite(v) or abs(v) > 1 for v in (left, right)):
                raise ValueError('Renderer emitted nonfinite or unlimited motor samples')
            self.source_peak = max(self.source_peak, abs(left), abs(right))
            self.samples.append((now, left, right))
            self.received += 1
        while len(self.samples) > self.capacity:
            self.samples.popleft()
            if self.prefill:
                self.prefill_pruned += 1
            else:
                self.dropped += 1
        self.max_depth = max(self.max_depth, len(self.samples))

    def take(self, now, gain=0.1, cap=SAMPLE_CAP):
        while self.samples and now - self.samples[0][0] > self.stale_seconds:
            self.samples.popleft()
            self.expired += 1
        if len(self.samples) < 8:
            # Discard an incomplete old block instead of replaying it later.
            self.expired += len(self.samples)
            self.samples.clear()
            self.underruns += 1
            return [(0.0, 0.0)] * 8
        out = []
        for _ in range(8):
            _, left, right = self.samples.popleft()
            scaled_left = left * gain
            scaled_right = right * gain
            if abs(scaled_left) >= cap or abs(scaled_right) >= cap:
                self.clipped += 1
            self.taken += 1
            if self.peak_shaping == 'soft' and max(abs(scaled_left), abs(scaled_right)) > cap * (2 / 3):
                self.shaped += 1
            if self.peak_shaping == 'hard':
                pair = (max(-cap, min(cap, scaled_left)), max(-cap, min(cap, scaled_right)))
            else:
                pair = (shape_sample(scaled_left, cap, 'soft'), shape_sample(scaled_right, cap, 'soft'))
            if max(abs(pair[0]), abs(pair[1])) >= cap:
                self.output_at_cap += 1
            out.append(pair)
        return out


def playback_nodes():
    run = subprocess.run(['pw-dump'], capture_output=True, text=True, check=True, timeout=2)
    return parse_nodes(json.loads(run.stdout))


def select_stream(serial, source_mode='application', app_name=None):
    """Application mode: exactly one playback stream of app_name, serial ignored.

    System mode keeps exact serial matching against audio sinks. Zero or
    multiple matches fail closed; there is no microphone fallback.
    """
    if source_mode == 'application':
        if not app_name:
            raise ValueError('Application playback selection requires an app name')
        matches = [n for n in playback_nodes() if n.get('app') == app_name
                   and n.get('media_class', 'Stream/Output/Audio') == 'Stream/Output/Audio']
    else:
        matches = [n for n in audio_nodes() if n['serial'] == serial
                   and n.get('media_class', 'Stream/Output/Audio') == 'Audio/Sink']
    if len(matches) != 1:
        raise ValueError('Selected playback stream is absent or ambiguous; no microphone fallback')
    return matches[0]


def validate_eof_result(result, target_present):
    """Run after motor cleanup: an EOF alone cannot prove target disappearance."""
    result['selected_playback_present_after_eof'] = target_present
    result['source_end_confirmed'] = not target_present
    if target_present:
        result.setdefault('error', 'Audio worker ended while selected playback still exists')


class TargetMonitor:
    """Metadata JSON parsing runs in another process, outside the motor GIL."""
    def __init__(self, target):
        self.target = target
        self.quit = threading.Event()
        self.lost = threading.Event()
        self.error = None
        self.process = None
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def start(self):
        self.process = subprocess.Popen([sys.executable, str(ROOT / 'tools/watch_playback.py'),
            json.dumps(self.target)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, start_new_session=True)
        self.thread.start()

    def watch(self):
        message = self.process.stdout.readline()
        if not self.quit.is_set():
            self.error = message.strip() or 'Playback monitor exited'
            self.lost.set()

    def close(self):
        self.quit.set()
        if self.process is not None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.process.wait(timeout=3)
        self.thread.join(timeout=3)


def read_available(worker, queue, now):
    saw = False
    # Bound work on each scheduler iteration, even if the producer misbehaves.
    for _ in range(4):
        try:
            raw = os.read(worker.stdout.fileno(), 4096)
        except BlockingIOError:
            break
        if not raw:
            return saw, True
        queue.push(raw, now)
        saw = True
    return saw, False


def drain_rumble(mixer, now):
    """Bounded nonblocking read of the optional JSON-lines rumble feed."""
    if mixer is None or mixer.fd is None or mixer.eof:
        return
    for _ in range(4):
        try:
            raw = os.read(mixer.fd, 4096)
        except BlockingIOError:
            return
        except OSError:
            mixer.disconnect()
            return
        if not raw:
            mixer.disconnect()
            return
        mixer.feed(raw, time.monotonic() if mixer.mode == 'overlay' else now)


def trim_prefill(queue, target=24):
    """Keep only the newest frames so two workers start with bounded latency."""
    if len(queue.samples) > target:
        excess = len(queue.samples) - target
        for _ in range(excess):
            queue.samples.popleft()
        queue.prefill_trim += excess
    queue.prefill = False


def drain_voice(gate, now):
    if gate is None or gate.fd is None or gate.eof:
        return
    for _ in range(4):
        try:
            raw = os.read(gate.fd, 4096)
        except BlockingIOError:
            return
        except OSError as exc:
            gate.disconnect('read_error: ' + str(exc))
            return
        if not raw:
            gate.disconnect()
            return
        gate.feed(raw, now)


def deliver(worker, queue, monitor, seconds, gain, stopped, result, emit=None, mixer=None,
            trigger_worker=None, trigger_queue=None, trigger_gain=0.5333,
            trigger_router=None, trigger_mode='both', pressure=None, duty=None, voice_gate=None,
            dyn=None, grip_enabled=True, pcm_consumer=None, frame_log=None,
            pcm_trigger=False, pcm_trigger_gain=0.3, pcm_pressure_kwargs=None, pcm_normalizer=None,
            pcm_envelope=None, pcm_trigger_selectors=None, pcm_trigger_motors=None, pcm_rumble_trigger_multiplier=1.0, native_trigger_transfer=False):
    if pcm_consumer is not None:
        return deliver_pcm(pcm_consumer, seconds, stopped, result, emit=emit, mixer=mixer,
                           pressure=pressure, duty=duty, dyn=dyn, grip_enabled=grip_enabled, frame_log=frame_log,
                           trigger_enabled=pcm_trigger, trigger_gain=pcm_trigger_gain,
                           trigger_mode=trigger_mode, trigger_router=trigger_router,
                           pressure_kwargs=pcm_pressure_kwargs, normalizer=pcm_normalizer, envelope=pcm_envelope,
                           trigger_selectors=pcm_trigger_selectors, trigger_motors=pcm_trigger_motors, rumble_trigger_multiplier=pcm_rumble_trigger_multiplier)
    if native_trigger_transfer:
        if pressure is None or trigger_router is None or mixer is None or getattr(mixer, 'mode', None) != 'overlay':
            raise ValueError('Native trigger transfer requires overlay, pressure and trigger routing')
        TRIGGER_GAIN.validate(gain)
        TRIGGER_GAIN.validate(trigger_gain)
        RUMBLE_TRIGGER_MULTIPLIER.validate(pcm_rumble_trigger_multiplier)
    content_grip = ContentFilter(result.get('dsp_content_mode', 'game'))
    content_trigger = ContentFilter(result.get('dsp_content_mode', 'game'))
    os.set_blocking(worker.stdout.fileno(), False)
    if trigger_worker is not None:
        os.set_blocking(trigger_worker.stdout.fileno(), False)
    streams = [worker.stdout] if trigger_worker is None else [worker.stdout, trigger_worker.stdout]
    last_data = None
    last_trigger = None
    deadline = time.monotonic() + 2
    queue.prefill = True
    if trigger_queue is not None:
        trigger_queue.prefill = True
    while len(queue.samples) < GRIP_PREFILL or (trigger_queue is not None and len(trigger_queue.samples) < TRIGGER_PREFILL):
        now = time.monotonic()
        saw, eof = read_available(worker, queue, now)
        if saw:
            last_data = now
        if trigger_queue is not None:
            tsaw, teof = read_available(trigger_worker, trigger_queue, now)
            if tsaw:
                last_trigger = now
            if teof:
                raise RuntimeError('Trigger worker ended before prefill')
        if eof or monitor.lost.is_set():
            raise RuntimeError('Audio worker/target ended before prefill')
        if stopped():
            result['stop_reason'] = 'signal_before_output'
            return
        if now > deadline:
            raise TimeoutError('No bounded audio prefill within two seconds')
        select.select(streams, [], [], 0.005)
    trim_prefill(queue, GRIP_PREFILL)
    if trigger_queue is not None:
        trim_prefill(trigger_queue, TRIGGER_PREFILL)
    started = time.monotonic()
    result['stream_start_monotonic_ns'] = time.monotonic_ns()
    result['reports_sent'] = result['nonzero_reports'] = result['float_nonzero_blocks'] = 0
    result['trigger_nonzero_blocks'] = 0
    result['encoded_peak_delta_from_128'] = 0
    result['max_host_lateness_ms'] = result['output_peak'] = result['trigger_output_peak'] = 0.0
    print('LIVE_STREAM_BEGIN', flush=True)
    count = 0
    # Correlate slow synchronous HID writes with next-frame scheduler lateness,
    # so a decision to isolate the writer can rest on data instead of a guess.
    emit_stats = {'writes': 0, 'total_us': 0, 'max_us': 0, 'over_4ms': 0, 'over_6ms': 0,
                  'late_frames': 0, 'late_after_slow': 0}
    last_emit_us = 0

    def finish_write_latency():
        if emit is None:
            return
        writes = emit_stats['writes']
        result['write_latency'] = {
            'mode': 'synchronous',
            'writes': writes,
            'mean_us': round(emit_stats['total_us'] / writes, 1) if writes else None,
            'max_us': emit_stats['max_us'],
            'over_4ms': emit_stats['over_4ms'],
            'over_6ms': emit_stats['over_6ms'],
            'late_frames_gt_4ms': emit_stats['late_frames'],
            'late_after_write_ge_6ms': emit_stats['late_after_slow'],
            'note': 'emit() wall time includes report wrap and synchronous HID write; lateness is '
                    'measured at the next scheduler entry; correlation only, not proof of causation'
        }

    while True:
        now = time.monotonic()
        if stopped():
            result['stop_reason'] = 'signal'
            break
        if monitor.lost.is_set():
            result['stop_reason'] = 'selected_playback_disappeared'
            result['target_monitor_error'] = monitor.error
            break
        if now >= started + seconds:
            result['stop_reason'] = 'duration_limit'
            break
        target = started + count * 0.008
        if now < target:
            time.sleep(min(target - now, 0.008))
            continue
        lateness = now - target
        result['max_host_lateness_ms'] = max(result['max_host_lateness_ms'], lateness * 1000)
        if lateness > 0.004:
            emit_stats['late_frames'] += 1
            if last_emit_us >= 6000:
                emit_stats['late_after_slow'] += 1
        if lateness > 0.024:
            result['stop_reason'] = 'scheduler_late'
            break
        saw, eof = read_available(worker, queue, now)
        if saw:
            last_data = now
        if trigger_queue is not None:
            tsaw, teof = read_available(trigger_worker, trigger_queue, now)
            if tsaw:
                last_trigger = now
            if teof:
                result['stop_reason'] = 'trigger_renderer_eof'
                break
        if eof:
            result['stop_reason'] = 'renderer_eof'
            break
        if last_data is None or now - last_data > 0.1:
            result['stop_reason'] = 'audio_stalled'
            break
        if trigger_queue is not None and (last_trigger is None or now - last_trigger > 0.1):
            result['stop_reason'] = 'trigger_audio_stalled'
            break
        if mixer is not None:
            drain_rumble(mixer, now)
            if mixer.mode == 'overlay' and not hasattr(mixer, 'receiver'):
                try:
                    mixer.pressure_sample(now)
                except OSError as exc:
                    result['stop_reason'] = 'native_proxy_lost'
                    result['error'] = str(exc)
                    break
        if voice_gate is not None:
            drain_voice(voice_gate, now)
        voice_gain_now = voice_gate.gain_at(now) if voice_gate is not None else 1.0
        pairs = content_grip.process(queue.take(now, gain))
        if mixer is not None:
            pairs = mixer.mix(pairs, now)
        if duty is not None:
            pairs = [duty.apply(left, right, now) for left, right in pairs]
        tpairs = content_trigger.process(trigger_queue.take(now, trigger_gain)) if trigger_queue is not None else None
        native_pairs = getattr(mixer, 'last_carrier_pairs', [(0.0, 0.0)] * 8)
        transfer_native = native_trigger_transfer and any(left or right for left, right in native_pairs)
        if transfer_native:
            # Both outputs derive independently from the unscaled carrier.
            scale = pcm_rumble_trigger_multiplier * trigger_gain
            tpairs = [(left + native_left * scale, right + native_right * scale)
                      for (left, right), (native_left, native_right) in zip(tpairs or [(0.0, 0.0)] * 8, native_pairs)]
        if voice_gain_now < 1.0:
            pairs = [(left * voice_gain_now, right * voice_gain_now) for left, right in pairs]
            if tpairs is not None:
                tpairs = [(left * voice_gain_now, right * voice_gain_now) for left, right in tpairs]
        if pressure is not None:
            try:
                left_travel, right_travel = (mixer.pressure_sample(now) if pressure == 'native_proxy'
                                             else pressure.poll())
            except (OSError, ValueError) as exc:
                result['stop_reason'] = 'pressure_input_lost'
                result['pressure_error'] = str(exc)
                break
            if transfer_native and pcm_trigger_selectors is not None:
                left_gain, right_gain = pair_gains(pcm_trigger_selectors[0], pcm_trigger_selectors[1], now * 1000,
                                                  left_travel, right_travel)
            elif transfer_native and pcm_trigger_motors is not None:
                left_gain = pcm_trigger_motors[0].step(now * 1000, left_travel * 100 / 255)
                right_gain = pcm_trigger_motors[1].step(now * 1000, right_travel * 100 / 255)
            else:
                left_gain, right_gain = pressure_gains(left_travel, right_travel, **((pcm_pressure_kwargs or {}) if transfer_native else {}))
            if tpairs is not None:
                pressure_mix = transfer_pressure if transfer_native else apply_pressure
                tpairs, pairs, duck = pressure_mix(tpairs, pairs, left_gain, right_gain)
            else:
                duck = 1.0 - 0.2 * max(left_gain, right_gain)
                pairs = [(left * duck, right * duck) for left, right in pairs]
            result['pressure'] = {'left': left_travel, 'right': right_travel,
                                  'left_gain': left_gain, 'right_gain': right_gain,
                                  'grip_duck': duck}
            if max(left_gain, right_gain) == 0:
                result['pressure_muted_reports'] = result.get('pressure_muted_reports', 0) + 1
            if duck < 1.0:
                result['pressure_ducked_reports'] = result.get('pressure_ducked_reports', 0) + 1
        if not grip_enabled:
            # The frame's grip columns stay enabled (admission requires both
            # grip bits) but carry neutral samples, so the grip motors are quiet.
            pairs = [(0.0, 0.0)] * 8
        peak = max(abs(v) for pair in pairs for v in pair)
        if tpairs is not None:
            route, trigger_samples, _ = trigger_router.select(tpairs, 'stereo' if transfer_native else trigger_mode)
        else:
            route, trigger_samples = MUTE, [0.0] * 8
        trigger_peak = max(abs(v) for v in trigger_samples)
        frame = trigger_encode(pairs, route, trigger_samples)
        if dyn is not None:
            for left, right in pairs:
                dyn.add_grip_float(left, right)
            if route != MUTE:
                for value in trigger_samples:
                    dyn.add_trigger_float(value)
            dyn.add_frame(frame, trigger_enabled=(route != MUTE))
        if emit:
            write_started = time.monotonic_ns()
            emit(frame)
            write_us = (time.monotonic_ns() - write_started) // 1000
            last_emit_us = write_us
            emit_stats['writes'] += 1
            emit_stats['total_us'] += write_us
            emit_stats['max_us'] = max(emit_stats['max_us'], write_us)
            if write_us >= 4000:
                emit_stats['over_4ms'] += 1
            if write_us >= 6000:
                emit_stats['over_6ms'] += 1
            if record_completed_frame(result, frame, peak, trigger_peak, route != MUTE):
                print('LIVE_NONZERO_BEGIN', flush=True)
            if transfer_native and route != MUTE:
                result['native_trigger_transfer_reports'] = result.get('native_trigger_transfer_reports', 0) + 1
        result['output_peak'] = max(result['output_peak'], peak)
        result['trigger_output_peak'] = max(result['trigger_output_peak'], trigger_peak)
        count += 1
    result['elapsed_ms'] = (time.monotonic() - started) * 1000
    result['stream_end_monotonic_ns'] = time.monotonic_ns()
    result['dsp_stream'] = {
        'grip_last_data_age_ms': max(0, time.monotonic() - last_data) * 1000 if last_data is not None else None,
        'trigger_last_data_age_ms': max(0, time.monotonic() - last_trigger) * 1000 if last_trigger is not None else None,
        'grip_pending_samples': len(queue.samples),
        'trigger_pending_samples': len(trigger_queue.samples) if trigger_queue is not None else None,
        'state': 'interrupted' if result.get('stop_reason') in ('audio_stalled', 'trigger_audio_stalled', 'renderer_eof', 'trigger_renderer_eof', 'selected_playback_disappeared') else 'ended',
        'scope': 'DSP worker output arrival at round end; not source audio or mechanical state'
    }
    finish_write_latency()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--serial', type=int, default=None, help='Playback serial (DSP mode only; required there)')
    parser.add_argument('--audio-source-mode', choices=('application', 'system'), default='application')
    parser.add_argument('--preset', required=True, type=Path)
    parser.add_argument('--auto-gain', type=Path)
    parser.add_argument('--seconds', type=int, choices=range(1, 31), default=10)
    parser.add_argument('--gain', type=float, default=0.1)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--label', default='unspecified playback')
    parser.add_argument('--moonlight-rumble-off', action='store_true', help='User confirmed Moonlight native rumble disabled')
    parser.add_argument('--moonlight-rumble-fd', type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument('--native-rumble-fd', type=int, help='Read JSON-lines rumble events from this fd; audio takes precedence, native rumble is a quiet fallback')
    parser.add_argument('--native-rumble-mode', choices=('fallback', 'overlay'), default='fallback')
    parser.add_argument('--pcm-socket', type=Path, default=None, help='Private forward socket the observer fans raw PCM into (grip-source pcm)')
    parser.add_argument('--pcm-player', type=int, default=0, choices=range(16))
    parser.add_argument('--pcm-socket-fd', type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument('--pcm-status-file', type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument('--pcm-continuous', action='store_true', help='Keep PCM device open until stopped; seconds is the statistics interval')
    parser.add_argument('--no-pcm-rumble-fallback', action='store_true')
    parser.add_argument('--pcm-seen-marker', type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument('--pcm-direct', action='store_true',
                        help='Accept packets sent straight from the Moonlight client; the kernel credential PID must match the packet (default: observer-forwarded)')
    parser.add_argument('--pcm-gain', type=float, default=0.3, help='PCM-only gain in (0,1.0]; independent of DSP gain (default 0.3, user-confirmed)')
    parser.add_argument('--log-frames', action='store_true', help='Write one JSON line per PCM report (capped at 3000) to the run directory')
    parser.add_argument('--pcm-trigger', action='store_true', help='Drive triggers from PCM (requires --grip-source pcm and --pressure-linked)')
    parser.add_argument('--pcm-rumble-trigger-multiplier', type=float, default=RUMBLE_TRIGGER_MULTIPLIER.default, help='Ordinary rumble grip-to-trigger multiplier, 0..4; output remains capped')
    parser.add_argument('--native-trigger-transfer', action='store_true', help='Transfer ordinary rumble to pressed triggers in DSP overlay using PCM trigger settings')
    parser.add_argument('--pcm-trigger-gain', type=float, default=TRIGGER_GAIN.default, help='PCM trigger gain in (0,1.0]; independent of --trigger-gain')
    parser.add_argument('--pcm-grip-boost', type=float, default=1.0, help='Max boost for quiet PCM grip passages, 1..16 (default 1.0 = off)')
    parser.add_argument('--pcm-grip-head-db', type=float, default=0.0, help='Grip envelope head transient in dB, 0..12 (default 0 = off)')
    parser.add_argument('--pcm-grip-head-ms', type=float, default=30.0, help='Head decay ms, 0..200')
    parser.add_argument('--pcm-grip-lockout-ms', type=float, default=70.0, help='Head lockout ms, 0..1000')
    parser.add_argument('--pcm-grip-release-ms', type=float, default=150.0, help='Silence after which grip output is zero, 0..1000')
    parser.add_argument('--pcm-grip-target', type=float, default=0.06, help='Envelope target for --pcm-grip-boost, (0,%s]' % SAMPLE_CAP)
    parser.add_argument('--pcm-trigger-motor', choices=('off', 'hold', 'pulse'), default='off',
                        help='Replace the pressure ramp with TriggerMotor hold or pulse output (default off; needs --pcm-trigger; not hardware-verified)')
    parser.add_argument('--pcm-trigger-motor-release-ms', type=float, default=150.0, help='Hold-mode tail after release, 0..1000 ms')
    parser.add_argument('--pcm-trigger-motor-pulse-ms', type=float, default=150.0, help='Pulse-mode tail after the stroke, 0..1000 ms')
    parser.add_argument('--pcm-trigger-mode', choices=('linear', 'auto'), default='linear',
                        help='linear: linear ramp only (default). auto: pick binary or linear gating per side from observed travel (offline selector, not hardware-verified)')
    parser.add_argument('--pcm-trigger-curve', default=None, help='Optional three-point response curve, e.g. 10:0,20:50,40:100 (travel%%:strength%%); default linear ramp')
    parser.add_argument('--pcm-trigger-start-pct', type=float, default=10.0, help='Travel percent where the PCM trigger mix starts (default 10)')
    parser.add_argument('--pcm-trigger-full-pct', type=float, default=20.0, help='Travel percent where the PCM trigger mix is full (default 20)')
    parser.add_argument('--pcm-wait', type=float, default=2.0, help='Seconds to wait for the first PCM before giving up (2..300)')
    parser.add_argument('--grip-source', choices=('dsp', 'pcm'), default='dsp',
                        help='Grip sample source; pcm is refused until a live PCM feed is connected')
    parser.add_argument('--dsp-mix-policy', choices=('overlay', 'audio_first', 'native_first'), default='overlay')
    parser.add_argument('--dsp-content-mode', choices=('game', 'music', 'movie'), default='game')
    parser.add_argument('--native-rumble-gain', type=float, default=.5)
    parser.add_argument('--native-rumble-socket', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--trigger-preset', type=Path, help='Second DSP preset for the trigger column; requires an independent capture of the same stream')
    parser.add_argument('--trigger-auto-gain', type=Path)
    parser.add_argument('--trigger-gain', type=float, default=0.5333)
    parser.add_argument('--trigger-mode', choices=('auto', 'both', 'stereo', 'left', 'right'), default='both')
    parser.add_argument('--pressure-linked', action='store_true',
                        help='Gate the trigger column and duck grips by physical LT/RT travel')
    parser.add_argument('--pressure-device', help='Vendor hidraw path used to resolve the physical evdev node')
    parser.add_argument('--duty-guard', action='store_true',
                        help='Cap sustained full-scale motor output (reimplemented DfoVibration duty idea)')
    parser.add_argument('--no-grip', action='store_true',
                        help='Mute the grip columns with neutral samples (the grip DSP still runs)')
    parser.add_argument('--peak-shaping', choices=PEAK_SHAPING_MODES, default='hard',
                        help='soft preserves low levels and progressively compresses peaks below the sample cap')
    # Kept as hidden fail-fast compatibility for commands copied during the
    # failed A/B. The active runtime no longer advertises or executes it.
    parser.add_argument('--isolate-writes', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--writer-capacity', type=int, default=4, help=argparse.SUPPRESS)
    voice_source = parser.add_mutually_exclusive_group()
    voice_source.add_argument('--voice-gate-fd', type=int,
                        help='Read JSON-lines p_voice from this fd; attenuate grips/triggers while speech is detected')
    voice_source.add_argument('--voice-vad', action='store_true',
                        help='Run the heuristic voice detector on the same stream and gate grips/triggers')
    parser.add_argument('--voice-filter-profile', choices=('balanced', 'moderate', 'strong'), default='balanced')
    parser.add_argument('--run', action='store_true', help='Enable actual bounded physical grip output')
    parser.add_argument('--owner-fd', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--run-id', help=argparse.SUPPRESS)
    parser.add_argument('--session-id', help=argparse.SUPPRESS)
    parser.add_argument('--cycle', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        validate_tags(args.run_id, args.session_id, args.cycle)
        with output_lease(args.run, args.owner_fd, session_id=args.session_id):
            return run_session(args, parser)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


def open_pcm_consumer(args, result):
    """Bind the private PCM socket without waiting for input or opening HID."""
    from pcm_live_consumer import PcmLiveConsumer
    consumer = PcmLiveConsumer(args.pcm_socket, args.pcm_player, args.pcm_gain, shaping=args.peak_shaping,
                               direct=args.pcm_direct, socket_fd=getattr(args, 'pcm_socket_fd', None),
                               rumble_fallback=not getattr(args, 'no_pcm_rumble_fallback', False))
    marker = getattr(args, 'pcm_seen_marker', None)
    consumer.pcm_seen = bool(marker is not None and marker.exists())
    consumer.pcm_seen_marker = marker
    consumer.prefill_wait = args.pcm_wait
    consumer.telemetry_enabled = args.pcm_status_file is not None
    if getattr(args, 'pcm_continuous', False):
        consumer.feed.max_ready = 100  # Bound mapped backlog to 100 ms.
    result['pcm_gain'] = args.pcm_gain
    result['pcm_waiting'] = False
    result['pcm_socket_bound'] = str(args.pcm_socket)
    return consumer


def run_session(args, parser):
    if getattr(args, 'pcm_continuous', False) and (args.grip_source != 'pcm' or args.pcm_status_file is None):
        parser.error('--pcm-continuous requires PCM source and a status file')
    if not math.isfinite(args.gain) or not 0.01 <= args.gain <= 1:
        parser.error('gain must be finite and within 0.01..1; sample cap is %s' % SAMPLE_CAP)
    if args.isolate_writes:
        parser.error('--isolate-writes is unsupported: the controller claim is held by the session thread '
                     '(observed "another thread is using" in a 30 s A/B); a separate writer process is required')
    if isinstance(args.writer_capacity, bool) or not 1 <= args.writer_capacity <= 64:
        parser.error('writer capacity must be within 1..64')
    if getattr(args, 'native_rumble_mode', 'fallback') == 'overlay':
        try:
            require_overlay_available()
        except ValueError as exc:
            parser.error(str(exc))
    if args.trigger_preset is not None:
        if not math.isfinite(args.trigger_gain) or not 0.01 <= args.trigger_gain <= 1:
            parser.error('trigger gain must be finite and within 0.01..1; sample cap is %s' % SAMPLE_CAP)
        if not args.trigger_preset.is_file():
            parser.error('trigger preset is unavailable: ' + str(args.trigger_preset))
        if args.trigger_auto_gain is not None and not args.trigger_auto_gain.is_file():
            parser.error('trigger auto-gain is unavailable: ' + str(args.trigger_auto_gain))
    if os.environ.get('FLYDIGI_MOCK_BUS'):
        parser.error('This evidence tool refuses FLYDIGI_MOCK_BUS')
    source_mode = getattr(args, 'audio_source_mode', 'application')
    if source_mode != 'application':
        parser.error('Only selected application playback streams are supported')
    pcm_mode = getattr(args, 'grip_source', 'dsp') == 'pcm'
    try:
        RUMBLE_TRIGGER_MULTIPLIER.validate(args.pcm_rumble_trigger_multiplier)
    except ValueError as exc:
        parser.error(str(exc))
    native_transfer = getattr(args, 'native_trigger_transfer', False)
    if native_transfer and (pcm_mode or not args.pressure_linked):
        parser.error('--native-trigger-transfer requires DSP mode and --pressure-linked')
    if native_transfer and (not math.isfinite(args.trigger_gain) or not .01 <= args.trigger_gain <= 1):
        parser.error('trigger gain must be finite and within 0.01..1')
    pcm_trigger = bool(getattr(args, 'pcm_trigger', False))
    if pcm_trigger or native_transfer:
        if pcm_trigger and not pcm_mode:
            parser.error('--pcm-trigger requires --grip-source pcm')
        if not args.pressure_linked:
            parser.error('--pcm-trigger requires --pressure-linked (trigger output is gated by pressure)')
        try:
            TRIGGER_GAIN.validate(args.pcm_trigger_gain)
        except ValueError as exc:
            parser.error(str(exc))
        if not (0 <= args.pcm_trigger_start_pct < args.pcm_trigger_full_pct <= 100):
            parser.error('--pcm-trigger-start-pct must be below --pcm-trigger-full-pct, both within 0..100')
    pcm_pressure_kwargs = {'start_pct': args.pcm_trigger_start_pct, 'full_pct': args.pcm_trigger_full_pct} \
        if (pcm_mode or native_transfer) else None
    if (pcm_mode or native_transfer) and args.pcm_trigger_curve:
        from trigger_curve import TriggerCurve
        try:
            points = [tuple(float(v) for v in item.split(':')) for item in args.pcm_trigger_curve.split(',')]
            pcm_pressure_kwargs = {'response': TriggerCurve(points)}
        except (ValueError, TypeError) as exc:
            parser.error('--pcm-trigger-curve must be three travel:strength pairs: ' + str(exc))
    pcm_normalizer = None
    if pcm_mode and not (1.0 <= args.pcm_grip_boost <= 16.0 and 0 < args.pcm_grip_target <= SAMPLE_CAP):
        parser.error('--pcm-grip-boost must be within 1..16 and --pcm-grip-target within (0, %s]' % SAMPLE_CAP)
    if pcm_mode and args.pcm_grip_boost > 1.0:
        from pcm_grip_map import EnvelopeNormalizer
        pcm_normalizer = EnvelopeNormalizer(target=args.pcm_grip_target, max_boost=args.pcm_grip_boost)
    pcm_envelope = None
    if pcm_mode and args.pcm_grip_head_db > 0.0:
        from grip_envelope import GripEnvelopeShaper
        pcm_envelope = GripEnvelopeShaper(head_db=args.pcm_grip_head_db, head_ms=args.pcm_grip_head_ms,
                                          lockout_ms=args.pcm_grip_lockout_ms, release_ms=args.pcm_grip_release_ms)
    if pcm_mode:
        if args.pcm_socket is None:
            parser.error('grip-source pcm requires --pcm-socket (the observer forward path)')
        if isinstance(args.pcm_gain, bool) or not math.isfinite(args.pcm_gain) or not 0 < args.pcm_gain <= 1.0:
            parser.error('--pcm-gain must be finite and within (0, 1.0]')
        if not math.isfinite(args.pcm_wait) or not 2 <= args.pcm_wait <= 300:
            parser.error('--pcm-wait must be within 2..300 seconds')
        target = None
    else:
        if args.serial is None:
            parser.error('--serial is required in DSP mode')
        target = select_stream(args.serial, app_name=getattr(args, 'playback_application_name', None) or 'Moonlight')
    if args.run and not args.baseline:
        parser.error('--run requires a verified baseline')
    if args.run and not args.moonlight_rumble_off:
        parser.error('Hardware output requires confirmation the source application native rumble is off')
    mixer = None
    native_socket = None
    native_mode = getattr(args, 'native_rumble_mode', 'fallback')
    if native_mode == 'overlay' and not getattr(args, 'native_rumble_socket', None):
        parser.error('Native overlay must be started through live_supervisor with its owned input proxy')
    if native_mode == 'overlay' and args.no_grip:
        parser.error('Native overlay requires grip output enabled')
    if native_mode == 'overlay':
        native_socket = connect_feedback(args.native_rumble_socket)
        native_socket.setblocking(False)
        mixer = NativeRumbleFeed(fd=native_socket.fileno(), mode='overlay', native_gain=args.gain, mix_policy=args.dsp_mix_policy)
        deadline = time.monotonic() + .5
        while time.monotonic() < deadline and mixer.pressure_updated is None:
            select.select([mixer.fd], [], [], .02)
            drain_rumble(mixer, time.monotonic())
        if mixer.disconnected or mixer.pressure_updated is None:
            native_socket.close()
            parser.error('Native proxy heartbeat unavailable before output')
    if args.native_rumble_fd is not None:
        if native_mode == 'overlay':
            parser.error('Cannot combine external rumble fd with managed overlay')
        try:
            os.set_blocking(args.native_rumble_fd, False)
        except OSError as exc:
            parser.error('native rumble fd is not usable: ' + str(exc))
        mixer = NativeRumbleFeed(fd=args.native_rumble_fd)
    if args.moonlight_rumble_fd is not None:
        if pcm_mode or mixer is not None:
            parser.error('Moonlight DSP rumble input requires DSP mode and a single native input source')
        import socket
        from moonlight_rumble import MoonlightRumbleFeed
        native_socket = socket.socket(fileno=os.dup(args.moonlight_rumble_fd))
        mixer = MoonlightRumbleFeed(native_socket, native_gain=args.gain, mix_policy=args.dsp_mix_policy)
    if native_transfer and (mixer is None or mixer.mode != 'overlay'):
        parser.error('--native-trigger-transfer requires a native overlay input')
    pressure = None
    if args.pressure_linked:
        try:
            pressure = 'native_proxy' if native_mode == 'overlay' else PressureReader(args.pressure_device)
        except (OSError, ValueError) as exc:
            parser.error('pressure input unavailable: ' + str(exc))
    pcm_trigger_motors = None
    motor_mode = getattr(args, 'pcm_trigger_motor', 'off')
    if motor_mode != 'off':
        if not (pcm_trigger or native_transfer):
            parser.error('--pcm-trigger-motor requires PCM or native trigger transfer')
        if getattr(args, 'pcm_trigger_mode', 'linear') == 'auto':
            parser.error('--pcm-trigger-motor and --pcm-trigger-mode auto are mutually exclusive')
        if not (0 <= args.pcm_trigger_motor_release_ms <= 1000 and 0 <= args.pcm_trigger_motor_pulse_ms <= 1000):
            parser.error('--pcm-trigger-motor-release-ms and --pcm-trigger-motor-pulse-ms must be within 0..1000')
        if args.pcm_trigger_curve:
            motor_points = [tuple(float(v) for v in item.split(':')) for item in args.pcm_trigger_curve.split(',')]
        else:
            start, full = args.pcm_trigger_start_pct, args.pcm_trigger_full_pct
            motor_points = [(start, 0.0), ((start + full) / 2.0, 50.0), (full, 100.0)]
        motor_curve = TriggerCurve(motor_points)
        pcm_trigger_motors = (TriggerMotor(motor_curve, mode=motor_mode,
                                           release_ms=args.pcm_trigger_motor_release_ms,
                                           pulse_ms=args.pcm_trigger_motor_pulse_ms),
                              TriggerMotor(motor_curve, mode=motor_mode,
                                           release_ms=args.pcm_trigger_motor_release_ms,
                                           pulse_ms=args.pcm_trigger_motor_pulse_ms))
    pcm_trigger_selectors = None
    if (pcm_trigger or native_transfer) and getattr(args, 'pcm_trigger_mode', 'linear') == 'auto':
        pcm_trigger_selectors = (TriggerModeSelector(linear_kwargs=pcm_pressure_kwargs or {}),
                                 TriggerModeSelector(linear_kwargs=pcm_pressure_kwargs or {}))
    duty = DutyGuard(sample_cap=SAMPLE_CAP) if args.duty_guard else None
    voice_gate = None
    if args.voice_gate_fd is not None:
        try:
            os.set_blocking(args.voice_gate_fd, False)
        except OSError as exc:
            parser.error('voice gate fd is not usable: ' + str(exc))
        voice_gate = gate_for_profile(args.voice_filter_profile, fd=args.voice_gate_fd)
    out = ROOT / 'evidence' / (args.run_id or 'live-grip-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    out.mkdir(parents=True)
    result = {'classification': 'real local PipeWire + DSP + physical grips' if args.run else 'real local PipeWire + DSP only; no HID opened',
              'run_id': out.name, 'supervisor_session_id': args.session_id, 'supervisor_cycle': args.cycle,
              'target': target, 'user_label': args.label, 'duration_limit_seconds': args.seconds,
              'audio_source_mode': source_mode,
              'gain': args.gain, 'sample_cap': SAMPLE_CAP,
              'peak_shaping': args.peak_shaping,
              'grip_output': not args.no_grip,
              'trigger_output': args.trigger_preset is not None or pcm_trigger or native_transfer,
              'trigger_gain': args.trigger_gain if args.trigger_preset is not None else None,
              'trigger_mode': args.trigger_mode if args.trigger_preset is not None else None,
              'trigger_sample_cap': SAMPLE_CAP,
              'prefill_target_frames': {'grip': GRIP_PREFILL,
                                        'trigger': TRIGGER_PREFILL if args.trigger_preset is not None else None},
              'pressure_linked': args.pressure_linked,
              'pressure_policy': 'trigger mix 10%..20% travel; grips duck 20% while active',
              'duty_guard': args.duty_guard,
              'duty_policy': 'sustained >= 85% of cap for 10s -> 60% for 5s; reimplemented idea, no DfoVibration code',
              'voice_gate': args.voice_gate_fd is not None or args.voice_vad,
              'voice_vad': args.voice_vad,
              'voice_filter_profile': args.voice_filter_profile,
              'voice_gate_policy': 'balanced legacy or strong normalized heuristic; whole-output attenuation, not source separation; EOF/250ms stale releases; not official-equivalent',
              'native_rumble_feed': mixer is not None,
              'native_rumble_mode': mixer.mode if mixer else 'off',
              'native_rumble_policy': mixer.stats()['policy'] if mixer else 'disabled',
              'moonlight_rumble_off_asserted': args.moonlight_rumble_off,
              'cleanup_errors': [], 'ram_unchanged': None,
              'timing_limit': 'Receipt/host scheduler times; no graph timestamps or measured audio-to-mechanical latency'}
    result['dsp_content_mode'] = args.dsp_content_mode
    grip_enabled = not args.no_grip
    result['native_trigger_transfer'] = native_transfer
    if native_transfer:
        result['native_trigger_settings'] = {'multiplier': args.pcm_rumble_trigger_multiplier,
                                             'pressure_mode': args.pcm_trigger_mode,
                                             'motor': args.pcm_trigger_motor}
    result['pcm_rumble_trigger_multiplier'] = args.pcm_rumble_trigger_multiplier
    result['pcm_continuous'] = getattr(args, 'pcm_continuous', False)
    if result['pcm_continuous']:
        result['duration_limit_seconds'] = None
    stopped_flag = False

    def stop(*_):
        nonlocal stopped_flag
        stopped_flag = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    queue = MotorQueue(peak_shaping=args.peak_shaping)
    trigger_queue = MotorQueue(peak_shaping=args.peak_shaping) if args.trigger_preset is not None else None
    trigger_router = TriggerRouter() if (trigger_queue is not None or pcm_trigger or native_transfer) else None
    dyn = DynamicsStats()
    monitor = None if pcm_mode else TargetMonitor(target)
    audit = None
    worker = trigger_worker = voice_detector_proc = None
    log = open(out / 'renderer.log', 'wb')
    frame_file = open(out / 'pcm-frames.jsonl', 'w', encoding='utf-8') if getattr(args, 'log_frames', False) else None
    frame_budget = {'left': 3000}

    def frame_log(record):
        if frame_file is None or frame_budget['left'] <= 0:
            return
        frame_budget['left'] -= 1
        frame_file.write(json.dumps(record, allow_nan=False) + '\n')
        frame_file.flush()
    monitor_started = False

    def ensure_monitor():
        nonlocal monitor_started
        if not monitor_started:
            monitor.start()
            monitor_started = True

    def start_worker(preset, auto_gain):
        # Revalidate immediately before each capture starts; each worker repeats this.
        current = select_stream(args.serial, app_name=getattr(args, 'playback_application_name', None) or 'Moonlight')
        if current != target:
            raise ValueError('Playback target changed before capture')
        renderer = ROOT / 'build/native/xhaptics-render'
        if not renderer.is_file():
            raise ValueError('Audio renderer missing: build/native/xhaptics-render is not present')
        cmd = [str(renderer), '-profile', str(preset),
               '-stream', str(target['serial']), '-duration', str(args.seconds + 3) + 's']
        if auto_gain:
            cmd += ['-auto-gain', str(auto_gain)]
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, start_new_session=True)

    def terminate_worker(proc, tag):
        if proc is None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=3)
            except ProcessLookupError:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)  # Only our audio worker group; it never owns HID.
                proc.wait(timeout=3)
                result[f'{tag}_force_killed'] = True

    pcm_consumer = None
    pcm_status_done = threading.Event()
    pcm_status_thread = None
    def start_workers():
        nonlocal worker, trigger_worker, voice_detector_proc, voice_gate, pcm_consumer
        if pcm_mode:
            return  # PCM consumer was opened and primed before device admission
        ensure_monitor()
        worker = start_worker(args.preset, args.auto_gain)
        if args.trigger_preset is not None:
            try:
                trigger_worker = start_worker(args.trigger_preset, args.trigger_auto_gain or args.auto_gain)
            except Exception:
                terminate_worker(worker, 'renderer')
                raise
        if args.voice_vad:
            voice_detector_proc = subprocess.Popen(
                [sys.executable, str(ROOT / 'tools/voice_detector.py'), '--serial', str(target['serial']),
                 '--seconds', str(args.seconds + 3), '--audio-source-mode', source_mode,
                 '--voice-profile', args.voice_filter_profile],
                stdout=subprocess.PIPE, stderr=log, start_new_session=True)
            os.set_blocking(voice_detector_proc.stdout.fileno(), False)
            voice_gate = gate_for_profile(args.voice_filter_profile, fd=voice_detector_proc.stdout.fileno())

    try:
        if pcm_mode:
            pcm_consumer = open_pcm_consumer(args, result)
            publish_pcm_status(pcm_consumer, result, force=True)
            if args.pcm_status_file is not None:
                pcm_status_thread = threading.Thread(target=pcm_status_writer,
                    args=(args.pcm_status_file, pcm_consumer, args.session_id, args.cycle, pcm_status_done, result), daemon=True)
                pcm_status_thread.start()
            result['pcm_waiting'] = True
            deadline = time.monotonic() + args.pcm_wait
            while len(pcm_consumer.feed.ready) < GRIP_PREFILL:
                pcm_consumer.poll(timeout=0.05)
                publish_pcm_status(pcm_consumer, result)
                if stopped_flag:
                    raise InterruptedError('PCM stopped before device admission')
                if time.monotonic() > deadline:
                    raise TimeoutError('No PCM within ' + str(args.pcm_wait) + ' seconds')
            result['pcm_waiting'] = False
            result['pcm_primed_stats'] = {**pcm_consumer.stats,
                                          'reject_reasons': dict(pcm_consumer.stats.get('reject_reasons', {}))}
        if not args.run:
            start_workers()
            deliver(worker, queue, monitor, args.seconds, args.gain, lambda: stopped_flag, result,
                    mixer=mixer, trigger_worker=trigger_worker, trigger_queue=trigger_queue,
                    trigger_gain=args.trigger_gain, trigger_router=trigger_router,
                    trigger_mode=args.trigger_mode, pressure=pressure, duty=duty, voice_gate=voice_gate, dyn=dyn, grip_enabled=grip_enabled, pcm_consumer=pcm_consumer, frame_log=frame_log, pcm_trigger=pcm_trigger, pcm_trigger_gain=args.pcm_trigger_gain, native_trigger_transfer=native_transfer, pcm_rumble_trigger_multiplier=args.pcm_rumble_trigger_multiplier, pcm_pressure_kwargs=pcm_pressure_kwargs, pcm_normalizer=pcm_normalizer, pcm_envelope=pcm_envelope, pcm_trigger_selectors=pcm_trigger_selectors, pcm_trigger_motors=pcm_trigger_motors)
        else:
            baseline = json.loads(args.baseline.read_text())
            info = baseline['info']
            if not baseline.get('consistent') or info['device_type'] != 153 or info['features_raw'] != 159 or info['firmware'][0] != 0x9086:
                raise ValueError('Only the verified local SKU153 / 0x9f / 0x9086 is admitted')
            setup, _, neutral, disable, restores = planned_frames(
                bytes.fromhex(baseline['ram']['6']['hex']), 'both', triggers=args.trigger_preset is not None or pcm_trigger or native_transfer)
            admission_started = time.monotonic_ns()
            with open_verified_controller(baseline) as ctrl:
                result['resolved_device'] = ctrl.path
                audit = LiveTransport(ctrl, setup + [neutral] + disable + restores,
                                      trace_limit=4096 if result['pcm_continuous'] else None)
                protocol = gpa6.Protocol(audit)
                with ctrl.claim():
                    device_session = DeviceOutputSession(ctrl, audit, protocol, baseline,
                                                         (setup, neutral, disable, restores), result)
                    device_session.verify()
                    result['device_admission_ms'] = (time.monotonic_ns() - admission_started) / 1e6
                    if pcm_consumer is not None:
                        result['pcm_admission_discarded'] = pcm_consumer.discard_pending()
                    start_workers()
                    with device_session.output():
                        deliver(worker, queue, monitor, args.seconds, args.gain, lambda: stopped_flag, result,
                                emit=device_session.send, mixer=mixer,
                                trigger_worker=trigger_worker, trigger_queue=trigger_queue,
                                trigger_gain=args.trigger_gain, trigger_router=trigger_router,
                                trigger_mode=args.trigger_mode, pressure=pressure, duty=duty, voice_gate=voice_gate, dyn=dyn, grip_enabled=grip_enabled, pcm_consumer=pcm_consumer, frame_log=frame_log, pcm_trigger=pcm_trigger, pcm_trigger_gain=args.pcm_trigger_gain, native_trigger_transfer=native_transfer, pcm_rumble_trigger_multiplier=args.pcm_rumble_trigger_multiplier, pcm_pressure_kwargs=pcm_pressure_kwargs, pcm_normalizer=pcm_normalizer, pcm_envelope=pcm_envelope, pcm_trigger_selectors=pcm_trigger_selectors, pcm_trigger_motors=pcm_trigger_motors)
    except SessionError as exc:
        result.update(exc.result_fields())
    except TimeoutError as exc:
        if pcm_mode and audit is None:
            result['stop_reason'] = 'pcm_wait_timeout'
            result['device_admitted'] = False
        else:
            result['error'] = str(exc)
    except InterruptedError as exc:
        if stopped_flag and audit is None:
            result['stop_reason'] = 'signal_before_output'
            result['device_admitted'] = False
        else:
            result['error'] = str(exc)
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        if pcm_consumer is not None:
            publish_pcm_status(pcm_consumer, result, force=True)
        pcm_status_done.set()
        if pcm_status_thread is not None:
            pcm_status_thread.join(timeout=2)
        if pcm_consumer is not None:
            pcm_consumer.close()
            result['pcm_feed'] = {'received': pcm_consumer.feed.received,
                                  'taken': pcm_consumer.feed.taken,
                                  'underruns': pcm_consumer.feed.underruns}
            result['pcm_mapping'] = pcm_consumer.feed.mapping_stats()
            result['pcm_consumer'] = dict(pcm_consumer.stats)
            last_pcm = pcm_consumer.stats.get('last_accepted_monotonic_ns')
            result['pcm_consumer']['age_at_close_ms'] = (
                max(0, time.monotonic_ns() - last_pcm) / 1e6 if last_pcm is not None else None)
        if monitor is not None and monitor.process is not None:
            try:
                monitor.close()
            except Exception as exc:
                result['cleanup_errors'].append('Playback monitor cleanup: ' + str(exc))
        # Kill only our audio process groups, including an orphaned recorder
        # if its renderer leader has already exited. These groups never own HID.
        terminate_worker(worker, 'renderer')
        terminate_worker(trigger_worker, 'trigger_renderer')
        terminate_worker(voice_detector_proc, 'voice_detector')
        if worker is not None:
            result['renderer_returncode'] = worker.returncode
        if trigger_worker is not None:
            result['trigger_renderer_returncode'] = trigger_worker.returncode
        if voice_detector_proc is not None:
            result['voice_detector_returncode'] = voice_detector_proc.returncode
        if result.get('stop_reason') == 'renderer_eof' and not pcm_mode:
            try:
                nodes = playback_nodes()
                present = any(n['serial'] == target['serial'] for n in nodes)
                validate_eof_result(result, present)
            except Exception as exc:
                result.setdefault('error', 'Cannot verify playback disappearance after EOF: ' + str(exc))
        log.close()
        if frame_file is not None:
            frame_file.close()
        result['queue'] = {k: getattr(queue, k) for k in
                           ('received', 'dropped', 'expired', 'underruns', 'max_depth', 'source_peak',
                             'prefill_pruned', 'prefill_trim', 'clipped', 'taken', 'shaped', 'output_at_cap', 'peak_shaping')}
        result['queue']['clip_ratio'] = (round(queue.clipped / queue.taken, 6)
                                         if queue.taken else None)
        result['queue']['clip_scope'] = 'pre-shaping scaled pair reaches cap; not post-shaping saturation'
        result['queue']['output_at_cap_ratio'] = round(queue.output_at_cap / queue.taken, 6) if queue.taken else None
        result['queue']['pending_discarded_at_stop'] = len(queue.samples)
        queue.samples.clear()
        result['partial_motor_bytes'] = len(queue.tail)
        if trigger_queue is not None:
            result['trigger_queue'] = {k: getattr(trigger_queue, k) for k in
                                       ('received', 'dropped', 'expired', 'underruns', 'max_depth', 'source_peak',
                                         'prefill_pruned', 'prefill_trim', 'clipped', 'taken', 'shaped', 'output_at_cap', 'peak_shaping')}
            result['trigger_queue']['clip_ratio'] = (round(trigger_queue.clipped / trigger_queue.taken, 6)
                                                     if trigger_queue.taken else None)
            result['trigger_queue']['clip_scope'] = 'pre-shaping scaled pair reaches cap; not post-shaping saturation'
            result['trigger_queue']['output_at_cap_ratio'] = (round(trigger_queue.output_at_cap / trigger_queue.taken, 6)
                                                              if trigger_queue.taken else None)
            result['trigger_queue']['pending_discarded_at_stop'] = len(trigger_queue.samples)
            trigger_queue.samples.clear()
            result['trigger_partial_motor_bytes'] = len(trigger_queue.tail)
        result['dynamics'] = dyn.stats()
        if trigger_router is not None:
            result['trigger_routes'] = trigger_router.stats()
        if mixer is not None:
            result['native_rumble'] = mixer.stats()
        if native_socket is not None:
            native_socket.close()
        if duty is not None:
            result['duty_guard_stats'] = duty.stats()
        if voice_gate is not None:
            result['voice_gate_stats'] = voice_gate.stats()
        if pressure == 'native_proxy':
            result['pressure_input'] = {'source': 'native_proxy', 'grabbed_by_proxy': True}
        elif pressure is not None:
            result['pressure_input'] = pressure.stats()
            try:
                pressure.close()
            except OSError as exc:
                result['pressure_close_error'] = str(exc)
        result['trace'] = list(audit.trace) if audit else []
        result['trace_scope'] = 'last 4096 transport records' if result.get('pcm_continuous') else 'full run'
        if audit is not None and audit.write_stats() is not None:
            result['hid_write'] = audit.write_stats()
        atomic_json(out / 'result.json', result)
        print(out)
        # Under a supervisor the parent reads result.json; dumping the full
        # dict to inherited stdout only bloats the long session log.
        if args.session_id is None:
            print(json.dumps({k: v for k, v in result.items() if k != 'trace'}, ensure_ascii=False, indent=2))
    return int('error' in result or bool(result['cleanup_errors']) or bool(result.get('cleanup_unavailable_device_lost'))
               or (args.run and not result.get('configuration_checks_ignored') and result['ram_unchanged'] is not True and result.get('device_admitted') is not False) or result.get('stop_reason') == 'scheduler_late'
               or result.get('stop_reason') in ('trigger_renderer_eof', 'trigger_audio_stalled', 'audio_stalled', 'pressure_input_lost'))


if __name__ == '__main__':
    raise SystemExit(main())
