#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import live_grip as lg  # noqa: E402
from pcm_grip_map import PcmFeed  # noqa: E402
from trigger_route import MUTE  # noqa: E402
from safety_limits import SAMPLE_CAP


class FakeConsumer:
    """Stands in for PcmLiveConsumer: feed plus a poll() that does nothing here."""
    def __init__(self, samples):
        self.feed = PcmFeed(0.1)
        self.feed.ready = list(samples)
        self.polls = 0

    def poll(self, timeout=0.0, now_ns=None):
        self.polls += 1
        return 0


class PcmBranch(unittest.TestCase):
    def test_pcm_branch_emits_valid_frames_from_feed(self):
        samples = [(0.01 * (i % 5), 0.0) for i in range(4000)]
        consumer = FakeConsumer(samples)
        frames, result, calls = [], {'max_host_lateness_ms': 0.0}, {'n': 0}

        def stopped():
            calls['n'] += 1
            return calls['n'] > 40

        lg.deliver(None, None, None, 5, 0, stopped, result, emit=frames.append,
                   pcm_consumer=consumer)
        self.assertEqual(result['grip_source'], 'pcm')
        self.assertGreater(len(frames), 0)
        self.assertEqual(result['stop_reason'], 'signal')
        self.assertGreater(consumer.feed.taken, 0)
        self.assertEqual(consumer.feed.taken, len(frames) * 8)

    def test_default_path_unchanged_without_consumer(self):
        import inspect
        self.assertIsNone(inspect.signature(lg.deliver).parameters['pcm_consumer'].default)

    def test_pcm_frames_do_not_route_trigger(self):
        consumer = FakeConsumer([(0.02, 0.02)] * 800)
        frames, result, calls = [], {'max_host_lateness_ms': 0.0}, {'n': 0}

        def stopped():
            calls['n'] += 1
            return calls['n'] > 20

        lg.deliver(None, None, None, 5, 0, stopped, result, emit=frames.append,
                   pcm_consumer=consumer)
        self.assertTrue(frames)
        # Each emitted frame must be exactly the trigger-muted encoding of the grip pairs
        # the feed produced, the same frame contract the DSP path uses.
        samples = [(0.02, 0.02)] * 800
        for frame in frames:
            self.assertEqual(len(frame), len(frames[0]))
        self.assertEqual(frames[0], lg.trigger_encode(samples[:8], MUTE, [0.0] * 8))



class PcmTickRate(unittest.TestCase):
    def test_processing_delay_does_not_send_overdue_motor_frame(self):
        from unittest.mock import patch
        import pcm_output
        clock = {'now': 0.0}
        class SlowConsumer(FakeConsumer):
            def poll(self, timeout=0.0, now_ns=None):
                clock['now'] += .030
        consumer = SlowConsumer([(.1, .1)] * 100)
        result, frames = {}, []
        with patch.object(pcm_output.time, 'monotonic', side_effect=lambda: clock['now']):
            pcm_output.deliver_pcm(consumer, 1, lambda: False, result, emit=frames.append)
        self.assertEqual(result['stop_reason'], 'scheduler_late')
        self.assertEqual(frames, [])
        self.assertEqual(result['reports_sent'], 0)
        self.assertEqual(result['nonzero_reports'], 0)
        self.assertGreaterEqual(result['max_host_lateness_ms'], 30)

    def test_published_snapshot_is_consistent_and_rate_limited(self):
        from unittest.mock import patch
        consumer = FakeConsumer([])
        consumer.telemetry_enabled = True
        consumer.stats = {'accepted': 1, 'reject_reasons': {'pcm_stale': 1}}
        result = {'supervisor_session_id': 'test', 'supervisor_cycle': 1, 'reports_sent': 1}
        with patch.object(lg.time, 'monotonic_ns', return_value=1_000_000_000):
            lg.publish_pcm_status(consumer, result)
        first = consumer.telemetry_snapshot
        consumer.stats['accepted'] = 2
        consumer.stats['reject_reasons']['pcm_stale'] = 3
        result['reports_sent'] = 2
        with patch.object(lg.time, 'monotonic_ns', return_value=1_500_000_000):
            lg.publish_pcm_status(consumer, result)
        self.assertIs(consumer.telemetry_snapshot, first)
        self.assertEqual(first['accepted'], 1)
        self.assertEqual(first['reports_sent'], 1)
        self.assertEqual(first['reject_reasons'], {'pcm_stale': 1})
        with patch.object(lg.time, 'monotonic_ns', return_value=1_600_000_000):
            lg.publish_pcm_status(consumer, result, force=True)
        self.assertEqual(consumer.telemetry_snapshot['accepted'], 2)
        self.assertEqual(consumer.telemetry_snapshot['reports_sent'], 2)
        self.assertEqual(consumer.telemetry_snapshot['sample_monotonic_ns'], 1_600_000_000)

    def test_periodic_statistics_do_not_require_observer_enabled(self):
        import tempfile
        import json
        from pathlib import Path
        from unittest.mock import patch
        consumer = FakeConsumer([])
        consumer.stats = {'accepted': 2}
        clock = {'now': 0}
        class Done:
            def is_set(self): return clock['now'] > 30
            def wait(self, seconds):
                clock['now'] += 1
                return False
        with tempfile.TemporaryDirectory() as directory, patch.object(lg.time, 'monotonic', side_effect=lambda: clock['now']):
            path = Path(directory) / 'pcm-live.json'
            consumer.telemetry_snapshot = lg.pcm_status_snapshot(consumer, 'test', 1, result={'reports_sent': 3750})
            lg.pcm_status_writer(path, consumer, 'test', 1, Done(), {'pcm_continuous': True, 'reports_sent': 3750})
            record = json.loads(path.with_name('pcm-segment-latest.json').read_text())
            self.assertEqual(record['segment'], 2)
            self.assertTrue(record['final'])
            self.assertEqual(record['totals']['reports_sent'], 3750)
            self.assertEqual(record['delta']['reports_sent'], 0)
            self.assertEqual(json.loads(path.read_text())['reports_sent'], 3750)

    def test_continuous_mode_crosses_statistics_boundary_until_stopped(self):
        from unittest.mock import patch
        clock = {'now': 0.0}
        class Consumer(FakeConsumer):
            def poll(self, timeout=0.0):
                clock['now'] += max(timeout, 0.00001)
        consumer = Consumer([(0.01, 0.0)] * 40000)
        result = {'pcm_continuous': True}
        frames = []
        with patch.object(lg.time, 'monotonic', side_effect=lambda: clock['now']), \
             patch.object(lg.time, 'monotonic_ns', side_effect=lambda: int(clock['now']*1e9)):
            lg.deliver_pcm(consumer, 30, lambda: clock['now'] >= 31, result, emit=frames.append)
        self.assertEqual(result['stop_reason'], 'signal')
        self.assertGreater(len(frames), 3750)
        self.assertGreaterEqual(clock['now'], 31)

    def test_one_report_per_eight_milliseconds(self):
        import time as _t
        consumer = FakeConsumer([(0.01, 0.0)] * 40000)
        out, result = [], {'max_host_lateness_ms': 0.0}
        t0 = _t.monotonic()
        lg.deliver_pcm(consumer, 1, lambda: False, result, emit=out.append)
        elapsed = _t.monotonic() - t0
        self.assertEqual(result['stop_reason'], 'duration_limit')
        self.assertGreaterEqual(result['stream_end_monotonic_ns'], result['stream_start_monotonic_ns'])
        rate = len(out) / elapsed
        self.assertGreater(rate, 100)   # ~125/s when real-time; the old step of 8 gave ~16/s
        self.assertLess(rate, 130)


class PcmFrameLog(unittest.TestCase):
    def test_frame_log_records_each_report_with_32_byte_frame(self):
        consumer = FakeConsumer([(0.03, -0.01)] * 800)
        records, result, calls = [], {'max_host_lateness_ms': 0.0}, {'n': 0}

        def stopped():
            calls['n'] += 1
            return calls['n'] > 10

        lg.deliver_pcm(consumer, 5, stopped, result, emit=lambda f: None,
                       frame_log=records.append)
        self.assertTrue(records)
        self.assertEqual(len(records), result['reports_sent'])
        for rec in records:
            self.assertEqual(len(bytes.fromhex(rec['frame_hex'])), 32)
            self.assertEqual(len(rec['pairs']), 8)
        self.assertEqual([r['tick'] for r in records], list(range(len(records))))


class PcmAccounting(unittest.TestCase):
    def test_pcm_loop_reports_sends_nonzero_and_peak(self):
        consumer = FakeConsumer([(0.02, 0.0)] * 800)
        frames, result, calls = [], {'max_host_lateness_ms': 0.0}, {'n': 0}

        def stopped():
            calls['n'] += 1
            return calls['n'] > 12

        lg.deliver(None, None, None, 5, 0, stopped, result, emit=frames.append, pcm_consumer=consumer)
        self.assertEqual(result['reports_sent'], len(frames))
        self.assertGreater(result['nonzero_reports'], 0)
        self.assertAlmostEqual(result['output_peak'], 0.02, places=6)

    def test_pcm_path_records_encoded_dynamics_and_mapping_stats(self):
        from dynamics import DynamicsStats
        consumer = FakeConsumer([(0.03, -0.02)] * 800)
        consumer.stats = {'accepted': 9, 'rejected': 1, 'frames': 432}
        dynamics = DynamicsStats()
        result, calls = {'max_host_lateness_ms': 0.0}, {'n': 0}

        def stopped():
            calls['n'] += 1
            return calls['n'] > 12

        lg.deliver_pcm(consumer, 5, stopped, result, dyn=dynamics)
        grip = result['dynamics']['grip']
        self.assertGreater(grip['encoded_samples'], 0)
        self.assertGreater(grip['levels_used'], 1)
        self.assertEqual(result['pcm_consumer']['accepted'], 9)
        self.assertEqual(result['pcm_mapping']['mapped_channel_samples'],
                         result['pcm_mapping']['mapped_pairs'] * 2)


class FakePressure:
    def __init__(self, travel):
        self.travel = travel

    def poll(self):
        return self.travel, self.travel


class PcmTrigger(unittest.TestCase):
    def test_continuous_prefill_can_wait_past_deadline_and_stop(self):
        from unittest.mock import Mock
        consumer = Mock()
        consumer.feed.ready = []
        consumer.prefill_wait = -1  # Deadline already expired.
        result = {'pcm_continuous': True}
        lg.deliver_pcm(consumer, 30, Mock(side_effect=[False, False, True]), result)
        self.assertEqual(consumer.poll.call_count, 3)
        self.assertEqual(result['stop_reason'], 'signal_before_output')
        with self.assertRaises(TimeoutError):
            lg.deliver_pcm(consumer, 30, lambda: False, {})

    def test_rumble_trigger_multiplier_scales_only_fallback_and_remains_capped(self):
        from trigger_route import TriggerRouter
        from unittest.mock import Mock
        def run(source, multiplier, amplitude=.1):
            consumer = FakeConsumer([(amplitude, amplitude)] * 100)
            consumer.source = source
            frames, records, result = [], [], {}
            router = Mock(wraps=TriggerRouter())
            lg.deliver_pcm(consumer, 1, lambda: len(records) >= 2, result,
                           pressure=FakePressure(255), trigger_enabled=True, trigger_gain=.3,
                           trigger_router=router, emit=frames.append, frame_log=records.append,
                           rumble_trigger_multiplier=multiplier)
            return result, frames, router.select.call_args.args[0]
        base, _, pairs = run('rumble', 1)
        doubled, _, doubled_pairs = run('rumble', 2)
        self.assertAlmostEqual(pairs[0][0], .1)
        self.assertAlmostEqual(doubled_pairs[0][0], pairs[0][0]*2)
        self.assertAlmostEqual(doubled['trigger_output_peak'], base['trigger_output_peak']*2)
        pcm, _, _ = run('pcm', 1)
        pcm_boost, _, _ = run('pcm', 4)
        self.assertEqual(pcm['trigger_output_peak'], pcm_boost['trigger_output_peak'])
        capped, frames, _ = run('rumble', 4, amplitude=.3)
        self.assertLessEqual(capped['trigger_output_peak'], SAMPLE_CAP)
        self.assertTrue(all(lg.live_report_allowed(b'\0'+frame) for frame in frames))
        zero, _, _ = run('rumble', 0)
        self.assertEqual(zero['trigger_output_peak'], 0)

    def test_failed_emitter_never_counts_successful_trigger_output(self):
        from trigger_route import TriggerRouter
        from unittest.mock import Mock
        consumer = FakeConsumer([(.1, .1)] * 100)
        consumer.source = 'rumble'
        result = {}
        with self.assertRaisesRegex(OSError, 'write failed'):
            lg.deliver_pcm(consumer, 1, lambda: False, result,
                           pressure=FakePressure(255), trigger_enabled=True, trigger_router=TriggerRouter(),
                           emit=Mock(side_effect=OSError('write failed')))
        self.assertEqual(result['reports_sent'], 0)
        self.assertEqual(result['nonzero_reports'], 0)
        self.assertEqual(result.get('trigger_reports', 0), 0)

    def test_trigger_only_rumble_counts_as_nonzero_completed_output(self):
        from trigger_route import TriggerRouter
        consumer = FakeConsumer([(.1, .1)] * 800)
        consumer.source = 'rumble'
        frames, records, result = [], [], {}
        lg.deliver_pcm(consumer, 5, lambda: len(records) >= 2, result,
                       pressure=FakePressure(255), trigger_enabled=True, trigger_gain=.3,
                       trigger_router=TriggerRouter(), emit=frames.append, frame_log=records.append)
        self.assertEqual(result['output_peak'], 0)
        self.assertGreater(result['trigger_output_peak'], 0)
        self.assertEqual(result['nonzero_reports'], len(frames))
        self.assertTrue(all(r['pairs'] == [(0.0, 0.0)] * 8 for r in records))

    def test_rumble_transfers_only_pressed_side_and_restores_on_release(self):
        from trigger_route import TriggerRouter, LEFT
        from unittest.mock import Mock
        consumer = FakeConsumer([(0.03, 0.02)] * 800)
        consumer.rumble_fallback = True
        consumer.source = 'rumble'
        consumer.pcm_seen = False
        pressure = Mock()
        pressure.poll.side_effect = [(255, 0), (0, 0)]
        records = []
        result = {}
        router = TriggerRouter()
        lg.deliver_pcm(consumer, 5, lambda: len(records) >= 2, result,
                       pressure=pressure, trigger_enabled=True, trigger_gain=.3,
                       trigger_router=router, frame_log=records.append)
        self.assertEqual(records[0]['pairs'], [(0.0, 0.02)] * 8)
        self.assertEqual(records[1]['pairs'], [(0.03, 0.02)] * 8)
        self.assertEqual(router.stats()['left'], 1)
        self.assertEqual(router.stats()['mute'], 1)

    def _run(self, travel, trigger_enabled=True):
        from trigger_route import TriggerRouter
        consumer = FakeConsumer([(0.03, 0.03)] * 800)
        frames, result, calls = [], {'max_host_lateness_ms': 0.0}, {'n': 0}

        def stopped():
            calls['n'] += 1
            return calls['n'] > 12

        lg.deliver_pcm(consumer, 5, stopped, result, emit=frames.append,
                       pressure=FakePressure(travel), trigger_enabled=trigger_enabled,
                       trigger_gain=0.3, trigger_mode='both', trigger_router=TriggerRouter())
        return frames, result

    def test_pressed_trigger_column_carries_samples(self):
        frames, result = self._run(255)
        self.assertTrue(frames)
        trig = [bytes(f)[5 + 3 * i] for f in frames for i in range(8)]
        self.assertTrue(any(b != 128 for b in trig))
        self.assertIn('trigger_reports', result)

    def test_released_trigger_column_stays_neutral(self):
        frames, _ = self._run(0)
        trig = [bytes(f)[5 + 3 * i] for f in frames for i in range(8)]
        self.assertTrue(all(b == 128 for b in trig))

    def test_trigger_refused_without_pressure_gating(self):
        from trigger_route import TriggerRouter
        consumer = FakeConsumer([(0.03, 0.03)] * 800)
        with self.assertRaises(ValueError):
            lg.deliver_pcm(consumer, 1, lambda: True, {'max_host_lateness_ms': 0.0},
                           pressure=None, trigger_enabled=True, trigger_router=TriggerRouter())

    def test_trigger_off_keeps_column_muted(self):
        frames, _ = self._run(255, trigger_enabled=False)
        trig = [bytes(f)[5 + 3 * i] for f in frames for i in range(8)]
        self.assertTrue(all(b == 128 for b in trig))


class PcmPressureThresholds(unittest.TestCase):
    def test_default_thresholds_keep_light_press_muted(self):
        from pressure_mix import gains
        left, _ = gains(13, 13)          # about 5 percent travel
        self.assertEqual(left, 0.0)

    def test_lower_thresholds_open_light_press(self):
        from pressure_mix import gains
        left, _ = gains(13, 13, start_pct=3.0, full_pct=8.0)
        self.assertGreater(left, 0.0)

    def test_deliver_pcm_uses_pcm_thresholds(self):
        from trigger_route import TriggerRouter
        consumer = FakeConsumer([(0.06, 0.06)] * 800)
        frames, result, calls = [], {'max_host_lateness_ms': 0.0}, {'n': 0}

        def stopped():
            calls['n'] += 1
            return calls['n'] > 6

        lg.deliver_pcm(consumer, 5, stopped, result, emit=frames.append,
                       pressure=FakePressure(13), trigger_enabled=True, trigger_gain=0.3,
                       trigger_mode='both', trigger_router=TriggerRouter(),
                       pressure_kwargs={'start_pct': 3.0, 'full_pct': 8.0})
        self.assertGreater(result['pressure']['left_gain'], 0.0)
        # The gate opens and the router selects a trigger route. Samples this small may still
        # quantize to neutral (about 0.0078 per step), so the byte itself is not asserted here.
        self.assertGreater(result.get('trigger_reports', 0), 0)


if __name__ == '__main__':
    unittest.main()
