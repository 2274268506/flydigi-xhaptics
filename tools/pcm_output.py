# SPDX-License-Identifier: GPL-3.0-or-later
"""PCM scheduling and motor-frame processing, without device ownership."""
import time
import os
from pcm_telemetry import publish_pcm_status
from pressure_mix import apply as apply_pressure, gains as pressure_gains, transfer as transfer_pressure
from trigger_mode import pair_gains
from trigger_route import MUTE, encode as trigger_encode
from output_accounting import record_completed_frame
from pcm_parameters import TRIGGER_GAIN, RUMBLE_TRIGGER_MULTIPLIER

GRIP_PREFILL = 24
TICK_SECONDS = 0.008
MAX_LATENESS_SECONDS = 0.024


def deliver_pcm(consumer, seconds, stopped, result, emit=None, mixer=None, pressure=None,
                duty=None, dyn=None, grip_enabled=True, frame_log=None, trigger_enabled=False,
                trigger_gain=TRIGGER_GAIN.default, trigger_mode='both', trigger_router=None, pressure_kwargs=None,
                normalizer=None, envelope=None, trigger_selectors=None, trigger_motors=None,
                rumble_trigger_multiplier=RUMBLE_TRIGGER_MULTIPLIER.default, dsp_feed=None):
    """Schedule mapped PCM/rumble blocks and pressure-gated trigger output.

    Device admission and cleanup belong to DeviceOutputSession. This loop only
    polls input and invokes the supplied emitter, until bounded duration, stop,
    lost pressure input or scheduler failure. Continuous mode skips the timer.
    """
    if trigger_selectors is not None and trigger_motors is not None:
        raise ValueError('trigger_selectors and trigger_motors are mutually exclusive')
    RUMBLE_TRIGGER_MULTIPLIER.validate(rumble_trigger_multiplier)
    # Python 3.12 on Windows uses a coarse uptime clock for monotonic().
    clock = time.perf_counter if os.name == 'nt' else time.monotonic
    poll_until = getattr(consumer, "poll_until", None)
    feed = consumer.feed
    result['grip_source'] = 'dsp' if dsp_feed is not None else 'pcm'
    if trigger_enabled and (pressure is None or trigger_router is None):
        raise ValueError('PCM trigger output requires pressure gating (--pressure-linked) and a trigger router')
    TRIGGER_GAIN.validate(trigger_gain)
    deadline = clock() + getattr(consumer, 'prefill_wait', 2.0)
    while len(feed.ready) < GRIP_PREFILL:
        consumer.poll(timeout=0.005)
        if stopped():
            result['stop_reason'] = 'signal_before_output'
            return
        if clock() > deadline and not result.get('pcm_continuous'):
            raise TimeoutError('No bounded PCM prefill within ' + str(getattr(consumer, 'prefill_wait', 2.0)) + ' seconds; consumer '
                               + str(consumer.stats) + ' ready=' + str(len(feed.ready)))
    started = clock()
    result['stream_start_monotonic_ns'] = time.monotonic_ns()
    result['reports_sent'] = result['nonzero_reports'] = result['float_nonzero_blocks'] = 0
    result['max_host_lateness_ms'] = result['output_peak'] = 0.0
    result['reports_sent'] = result['nonzero_reports'] = 0
    print('LIVE_STREAM_BEGIN', flush=True)
    count = 0
    while True:
        now = clock()
        if stopped():
            result['stop_reason'] = 'signal'
            break
        if not result.get('pcm_continuous') and now >= started + seconds:
            result['stop_reason'] = 'duration_limit'
            break
        target = started + count * TICK_SECONDS
        if now < target:
            if poll_until is None:
                consumer.poll(timeout=min(target - now, TICK_SECONDS))
            else:
                poll_until(target)
            continue
        lateness = now - target
        result['max_host_lateness_ms'] = max(result['max_host_lateness_ms'], lateness * 1000)
        if lateness > MAX_LATENESS_SECONDS:
            result['stop_reason'] = 'scheduler_late'
            break
        consumer.poll(timeout=0.0)
        dsp_sides = (False, False)
        rumble_transfer = dsp_feed is None and trigger_enabled and getattr(consumer, 'source', None) == 'rumble'
        pairs = feed.take(8)
        if normalizer is not None:
            pairs = normalizer.process(pairs)
        if envelope is not None:
            pairs = envelope.process(pairs)
        if duty is not None:
            pairs = [duty.apply(left, right, now) for left, right in pairs]
        tpairs = None
        tick_pressure = None
        if trigger_enabled and dsp_feed is not None:
            tpairs, dsp_sides = dsp_feed.trigger_block(trigger_gain, rumble_trigger_multiplier)
        elif trigger_enabled:
            # Trigger samples come from the same PCM envelope with their own gain.
            scale = rumble_trigger_multiplier if rumble_transfer else trigger_gain
            tpairs = [(left * scale, right * scale) for left, right in pairs]
        if pressure is not None:
            try:
                left_travel, right_travel = (mixer.pressure_sample(now) if pressure == 'native_proxy'
                                             else pressure.poll())
            except (OSError, ValueError) as exc:
                result['stop_reason'] = 'pressure_input_lost'
                result['pressure_error'] = str(exc)
                break
            if trigger_selectors is not None:
                left_gain, right_gain = pair_gains(trigger_selectors[0], trigger_selectors[1], now * 1000.0,
                                                   left_travel, right_travel)
            elif trigger_motors is not None:
                # TriggerMotor takes travel in percent; it replaces the pressure ramp for that side.
                now_ms = now * 1000.0
                left_gain = trigger_motors[0].step(now_ms, left_travel * 100.0 / 255.0)
                right_gain = trigger_motors[1].step(now_ms, right_travel * 100.0 / 255.0)
            else:
                left_gain, right_gain = pressure_gains(left_travel, right_travel, **(pressure_kwargs or {}))
            if tpairs is not None:
                pressure_mix = transfer_pressure if rumble_transfer else apply_pressure
                tpairs, pairs, duck = pressure_mix(tpairs, pairs, left_gain, right_gain)
                if any(dsp_sides):
                    pairs = [(0. if dsp_sides[0] and left_gain else l,
                              0. if dsp_sides[1] and right_gain else r) for l, r in pairs]
            else:
                duck = 1.0 - 0.2 * max(left_gain, right_gain)
                pairs = [(left * duck, right * duck) for left, right in pairs]
            result['pressure'] = {'left': left_travel, 'right': right_travel,
                                  'left_gain': left_gain, 'right_gain': right_gain, 'grip_duck': duck}
            tick_pressure = [left_travel, right_travel]
            if max(left_gain, right_gain) == 0:
                result['pressure_muted_reports'] = result.get('pressure_muted_reports', 0) + 1
        if not grip_enabled:
            pairs = [(0.0, 0.0)] * 8
        if tpairs is not None:
            route, trigger_samples, _ = trigger_router.select(tpairs, 'stereo' if rumble_transfer else trigger_mode)
        else:
            route, trigger_samples = MUTE, [0.0] * 8
        frame = trigger_encode(pairs, route, trigger_samples)
        if dyn is not None:
            for left, right in pairs:
                dyn.add_grip_float(left, right)
            if route != MUTE:
                for value in trigger_samples:
                    dyn.add_trigger_float(value)
            dyn.add_frame(frame, trigger_enabled=(route != MUTE))
        if frame_log is not None:
            frame_log({'tick': count, 'monotonic_ns': time.monotonic_ns(), 'pairs': pairs,
                       'frame_hex': bytes(frame).hex(), 'pressure': tick_pressure})
        peak = max(abs(v) for pair in pairs for v in pair)
        result['output_peak'] = max(result.get('output_peak', 0.0), peak)
        trigger_peak = max(abs(value) for value in trigger_samples) if route != MUTE else 0.0
        result['trigger_output_peak'] = max(result.get('trigger_output_peak', 0.0), trigger_peak)
        if emit is not None:
            send_lateness = clock() - target
            result['max_host_lateness_ms'] = max(result['max_host_lateness_ms'], send_lateness * 1000)
            if send_lateness > MAX_LATENESS_SECONDS:
                result['stop_reason'] = 'scheduler_late'
                break
            emit(frame)
            if record_completed_frame(result, frame, peak, trigger_peak, route != MUTE):
                print('LIVE_NONZERO_BEGIN', flush=True)
        publish_pcm_status(consumer, result)
        count += 1   # one report (8 samples at 1 kHz) per 8 ms tick, as in the DSP path
    result['stream_end_monotonic_ns'] = time.monotonic_ns()
    result['pcm_feed'] = {'received': feed.received, 'taken': feed.taken, 'underruns': feed.underruns}
    result['pcm_mapping'] = feed.mapping_stats()
    result['pcm_consumer'] = dict(getattr(consumer, 'stats', {}))
    if dyn is not None:
        result['dynamics'] = dyn.stats()

