# SPDX-License-Identifier: GPL-3.0-or-later
import os
import json
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from live_grip import (MotorQueue, LiveTransport, live_report_allowed, read_available, trim_prefill,
                       validate_eof_result, deliver, run_session)
from safety_limits import SAMPLE_CAP  # noqa: E402
from flydigi import gpa6
from start_moonlight import build_command, resolve
from controller_selection import choose_identity


class Fake:
    report_layout = gpa6.ReportLayout(0, 32)
    def __init__(self): self.writes = []; self.connected = True
    def check_connected(self):
        if not self.connected: raise OSError(19, 'No such device')
    def send(self, report, **kwargs): self.writes.append(bytes(report)); return []


class QueueSafety(unittest.TestCase):
    def test_eof_does_not_masquerade_as_source_close(self):
        failed_worker = {'renderer_returncode': 1}
        validate_eof_result(failed_worker, True)
        self.assertIn('error', failed_worker)
        self.assertFalse(failed_worker['source_end_confirmed'])
        ended_source = {'renderer_returncode': 1}
        validate_eof_result(ended_source, False)
        self.assertNotIn('error', ended_source)
        self.assertTrue(ended_source['source_end_confirmed'])
    def test_split_float_pair_is_never_decoded_early(self):
        q = MotorQueue()
        raw = struct.pack('<4f', 0.5, -0.5, 0.25, 0)
        q.push(raw[:5], 1)
        self.assertEqual(q.received, 0)
        q.push(raw[5:], 1.001)
        self.assertEqual(q.received, 2)
        self.assertEqual(q.tail, b'')

    def test_prefill_overflow_is_separate_from_runtime_drops(self):
        q = MotorQueue()
        q.prefill = True
        q.push(struct.pack('<ff', 0.5, -0.5) * 80, 1)
        self.assertEqual(q.prefill_pruned, 16)
        self.assertEqual(q.dropped, 0)
        self.assertEqual(len(q.samples), 64)
        trim_prefill(q)
        self.assertFalse(q.prefill)
        self.assertEqual(q.prefill_trim, 40)
        self.assertEqual(len(q.samples), 24)
        q32 = MotorQueue()
        q32.prefill = True
        q32.push(struct.pack('<ff', 0.5, -0.5) * 40, 1)
        trim_prefill(q32, 32)
        self.assertEqual(q32.prefill_trim, 8)
        self.assertEqual(len(q32.samples), 32)
        q.push(struct.pack('<ff', 0.5, -0.5) * 50, 1.001)
        self.assertEqual(q.dropped, 10)
        self.assertEqual(q.prefill_pruned, 16)

    def test_oldest_overflow_dropped_and_stale_neutral(self):
        q = MotorQueue()
        q.push(struct.pack('<ff', 0.5, -0.5) * 80, 1)
        self.assertEqual(q.dropped, 16)
        self.assertEqual(q.max_depth, 64)
        self.assertEqual(q.take(1.101), [(0, 0)] * 8)
        self.assertEqual(q.expired, 64)
        self.assertEqual(q.underruns, 1)

    def test_incomplete_block_is_neutral_not_delayed(self):
        q = MotorQueue()
        q.push(struct.pack('<ff', 1, -1) * 7, 1)
        self.assertEqual(q.take(1), [(0, 0)] * 8)
        self.assertEqual(len(q.samples), 0)
        q.push(struct.pack('<ff', 0.5, -0.5) * 8, 1.01)
        for left, right in q.take(1.01, 1):
            self.assertEqual((left, right), (SAMPLE_CAP, -SAMPLE_CAP))

    def test_nonfinite_or_unlimited_samples_fail(self):
        for value in (float('nan'), float('inf'), 1.01, -1.01):
            with self.assertRaises(ValueError): MotorQueue().push(struct.pack('<ff', value, 0), 1)

    def test_real_pipe_read_is_bounded_and_eof_detected(self):
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, 'rb', buffering=0) as pipe:
            class Worker: stdout = pipe
            os.set_blocking(read_fd, False)
            os.write(write_fd, struct.pack('<ff', 0.5, 0.25) * 32)
            q = MotorQueue()
            self.assertEqual(read_available(Worker(), q, 1), (True, False))
            os.close(write_fd)
            self.assertEqual(read_available(Worker(), q, 1.01), (False, True))
            self.assertEqual(q.received, 32)


class DeliverTelemetry(unittest.TestCase):
    def test_write_latency_telemetry_records_emit(self):
        import threading
        import time
        read_fd, write_fd = os.pipe()
        pipe = os.fdopen(read_fd, 'rb', buffering=0)
        os.set_blocking(read_fd, False)
        os.write(write_fd, struct.pack('<ff', 0.05, 0.04) * 40)

        class Worker:
            stdout = pipe

        class Monitor:
            lost = threading.Event()
            error = None

        result = {}
        emitted = []

        def emit(frame):
            time.sleep(0.002)
            emitted.append(frame)

        try:
            deliver(Worker(), MotorQueue(), Monitor(), 0.06, 1.0, lambda: False, result, emit=emit)
        finally:
            os.close(write_fd)
            pipe.close()
        self.assertGreater(len(emitted), 0)
        self.assertIn('write_latency', result)
        stats = result['write_latency']
        self.assertEqual(stats['writes'], len(emitted))
        self.assertGreaterEqual(stats['max_us'], 1500)
        self.assertGreaterEqual(stats['mean_us'], 1500)
        for key in ('over_4ms', 'over_6ms', 'late_frames_gt_4ms', 'late_after_write_ge_6ms'):
            self.assertIn(key, stats)

    def test_grip_disabled_sends_neutral_grip_columns(self):
        import threading
        read_fd, write_fd = os.pipe()
        pipe = os.fdopen(read_fd, 'rb', buffering=0)
        os.set_blocking(read_fd, False)
        os.write(write_fd, struct.pack('<ff', 0.05, 0.04) * 40)

        class Worker:
            stdout = pipe

        class Monitor:
            lost = threading.Event()
            error = None

        result = {}
        frames = []
        try:
            deliver(Worker(), MotorQueue(), Monitor(), 0.06, 1.0, lambda: False, result,
                    emit=frames.append, grip_enabled=False)
        finally:
            os.close(write_fd)
            pipe.close()
        self.assertTrue(frames)
        for frame in frames:
            for i in range(8):
                self.assertEqual(frame[6 + i * 3], 128)   # left grip neutral
                self.assertEqual(frame[7 + i * 3], 128)   # right grip neutral

class TransportSafety(unittest.TestCase):
    def test_only_bounded_two_grip_frames_pass(self):
        frame = gpa6.waveform([0] * 8, [0.06] * 8, [-0.06] * 8, selector=3)
        self.assertTrue(live_report_allowed(b'\0' + frame))
        for bad in (gpa6.waveform([0] * 8, [SAMPLE_CAP * 1.5] * 8, [0] * 8, selector=3),   # above the cap
                    gpa6.waveform([0.01] * 8, [0] * 8, [0] * 8, enabled=(True, True, True), selector=3),
                    gpa6.waveform([0] * 8, [0] * 8, [0] * 8, selector=0),
                    gpa6.frame(0xa4), gpa6.frame(0x53)):
            self.assertFalse(live_report_allowed(b'\0' + bad))
        corrupt = bytearray(frame); corrupt[31] ^= 1
        self.assertFalse(live_report_allowed(b'\0' + corrupt))

    def test_admission_and_disconnect_guard(self):
        fake = Fake(); transport = LiveTransport(fake, [])
        report = b'\0' + gpa6.waveform([0] * 8, [0.04] * 8, [0.03] * 8, selector=3)
        with self.assertRaises(ValueError): transport.send(report, wait=0)
        transport.admitted = True
        with self.assertRaises(ValueError): transport.send(report, wait=0.1)
        with self.assertRaises(ValueError): transport.send(b'\0' + gpa6.frame(0xa7), wait=0)
        transport.send(report, wait=0)
        self.assertEqual(fake.writes, [report])
        fake.connected = False
        with self.assertRaises(OSError): transport.send(report, wait=0)
        self.assertEqual(fake.writes, [report])

    def test_write_duration_is_recorded(self):
        import time
        class Slow(Fake):
            def send(self, report, **kwargs):
                time.sleep(0.002)
                return super().send(report, **kwargs)
        transport = LiveTransport(Slow(), [])
        transport.admitted = True
        report = b'\0' + gpa6.waveform([0] * 8, [0.04] * 8, [0.03] * 8, selector=3)
        transport.send(report, wait=0)
        self.assertGreaterEqual(transport.trace[-1]['write_duration_us'], 1500)


class TransportLifetime(unittest.TestCase):
    def test_write_totals_survive_trace_eviction(self):
        from unittest.mock import patch
        import motor_transport
        fake = Fake()
        transport = LiveTransport(fake, [], trace_limit=2)
        report = b'\0' + gpa6.waveform([0] * 8, [.04] * 8, [.03] * 8, selector=3)
        with self.assertRaises(ValueError): transport.send(report, wait=0)
        self.assertIsNone(transport.write_stats())
        transport.admitted = True
        ticks = iter(range(0, 100_000, 1_000))
        with patch.object(motor_transport.time, 'monotonic_ns', side_effect=lambda: next(ticks)):
            fake.connected = False
            with self.assertRaises(OSError): transport.send(report, wait=0)
            fake.connected = True
            for _ in range(3): transport.send(report, wait=0)
        self.assertEqual(len(transport.trace), 2)
        self.assertTrue(all('error' not in item for item in transport.trace))
        stats = transport.write_stats()
        self.assertEqual(stats['writes'], 4)
        self.assertEqual(stats['completed'], 3)
        self.assertEqual(stats['failures'], 1)
        self.assertEqual(stats['mean_us'], 1)
        self.assertEqual(stats['max_us'], 1)


class ProfileSafety(unittest.TestCase):
    def test_generic_candidate_keeps_caps_and_optional_vad_off(self):
        root = Path(__file__).resolve().parents[1]
        profile = json.loads((root / 'profiles/generic-audio-trigger-candidate.json').read_text())
        self.assertEqual(profile['sample_cap'], SAMPLE_CAP)
        self.assertEqual(profile['trigger_sample_cap'], SAMPLE_CAP)
        self.assertFalse(profile['voice_vad'])
        self.assertTrue(profile['grip_output'])
        self.assertIn('candidate', profile['status'])
        profile.update(preset=__file__, auto_gain=__file__, baseline=__file__, trigger_preset=__file__)
        cmd = build_command(profile, [{'app': 'Moonlight', 'serial': 7}])
        self.assertNotIn('--run', cmd)
        self.assertNotIn('--voice-vad', cmd)
        self.assertNotIn('--no-grip', cmd)
        self.assertIn('--duty-guard', cmd)
        self.assertIn('--pressure-linked', cmd)

    def test_grip_output_switch_maps_to_no_grip(self):
        nodes = [{'app': 'Moonlight', 'serial': 10}]
        self.assertNotIn('--no-grip', build_command(self.profile(), nodes))
        off = build_command(dict(self.profile(), grip_output=False), nodes)
        self.assertIn('--no-grip', off)
        with self.assertRaises(ValueError):
            build_command(dict(self.profile(), grip_output='false'), nodes)

    def test_isolate_writes_profile_is_rejected(self):
        nodes = [{'app': 'Moonlight', 'serial': 10}]
        self.assertNotIn('--isolate-writes', build_command(self.profile(), nodes))
        with self.assertRaisesRegex(ValueError, 'separate writer process'):
            build_command(dict(self.profile(), isolate_writes=True), nodes)
        with self.assertRaises(ValueError):
            build_command(dict(self.profile(), isolate_writes='x'), nodes)

    def test_legacy_isolate_flag_fails_before_stream_or_device_access(self):
        class Parser:
            def error(self, message):
                raise ValueError(message)

        args = SimpleNamespace(gain=0.3, isolate_writes=True, writer_capacity=4)
        with self.assertRaisesRegex(ValueError, 'separate writer process'):
            run_session(args, Parser())

    def test_saved_uuid_selection_survives_node_renumber_only(self):
        info = dict(device_type=153, features_raw=159, connection_mode=0, firmware=[0x9086, 0])
        baseline = {'uid_before': 'unit-A', 'info': info, 'device': '/dev/hidraw2'}
        observations = [{'path': '/dev/hidraw2', 'uuid': 'unit-B', 'info': info},
                        {'path': '/dev/hidraw3', 'uuid': 'unit-A', 'info': info}]
        self.assertEqual(choose_identity(observations, baseline), '/dev/hidraw3')
        with self.assertRaises(ValueError): choose_identity([], baseline)
        with self.assertRaises(ValueError): choose_identity([observations[1]] * 2, baseline)
        for change in ({'device_type': 150}, {'features_raw': 0}, {'firmware': [0x9068, 0]}, {'connection_mode': 1}):
            with self.assertRaises(ValueError):
                choose_identity([dict(observations[1], info=dict(info, **change))], baseline)
    def profile(self):
        return {'schema': 1, 'kind': 'experimental-audio-only-grip-profile', 'sample_cap': SAMPLE_CAP,
                'trigger_output': False, 'native_rumble_mix': False, 'voice_suppression': False,
                'gain': 0.3, 'playback_application_name': 'Moonlight', 'default_seconds': 10,
                'preset': __file__, 'auto_gain': __file__, 'baseline': __file__, 'name': 'manual test'}

    def test_resolves_new_serial_each_start_and_defaults_to_capture_only(self):
        p = self.profile()
        a = build_command(p, [{'app': 'Moonlight', 'serial': 10}])
        b = build_command(p, [{'app': 'Moonlight', 'serial': 20}])
        self.assertNotIn('--run', a)
        self.assertEqual(a[a.index('--serial') + 1], '10')
        self.assertEqual(b[b.index('--serial') + 1], '20')
        with self.assertRaises(ValueError): build_command(p, [], run=True, rumble_off=True)
        with self.assertRaises(ValueError): build_command(p, [{'app': 'Moonlight', 'serial': 1}] * 2)

    def test_rejects_unsafe_or_unimplemented_profile_paths(self):
        nodes = [{'app': 'Moonlight', 'serial': 10}]
        for change in ({'sample_cap': 1}, {'trigger_output': True}, {'native_rumble_mix': True},
                       {'voice_suppression': True}, {'gain': float('nan')}, {'gain': True}, {'default_seconds': 100}):
            with self.assertRaises(ValueError): build_command(dict(self.profile(), **change), nodes)
        with self.assertRaises(ValueError): build_command(self.profile(), nodes, run=True)
        self.assertIn('--run', build_command(self.profile(), nodes, run=True, rumble_off=True))

    def test_profile_argument_is_project_relative(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(resolve(Path('profiles/x.json')), root / 'profiles/x.json')
        self.assertEqual(resolve(Path('/tmp/x.json')), Path('/tmp/x.json'))

    def trigger_profile(self):
        return dict(self.profile(), trigger_output=True, trigger_preset=__file__,
                    trigger_gain=0.5333, trigger_mode='both', trigger_sample_cap=SAMPLE_CAP,
                    pressure_linked=True)

    def test_trigger_profile_passes_preset_gain_and_route(self):
        nodes = [{'app': 'Moonlight', 'serial': 10}]
        cmd = build_command(self.trigger_profile(), nodes)
        self.assertEqual(cmd[cmd.index('--trigger-preset') + 1], __file__)
        self.assertEqual(cmd[cmd.index('--trigger-gain') + 1], '0.5333')
        self.assertEqual(cmd[cmd.index('--trigger-mode') + 1], 'both')
        auto_cmd = build_command(dict(self.trigger_profile(), trigger_mode='auto'), nodes)
        self.assertEqual(auto_cmd[auto_cmd.index('--trigger-mode') + 1], 'auto')
        self.assertIn('--pressure-linked', cmd)
        self.assertNotIn('--trigger-preset', build_command(self.profile(), nodes))
        self.assertNotIn('--pressure-linked', build_command(self.profile(), nodes))
        self.assertIn('--trigger-preset', build_command(self.trigger_profile(), nodes, run=True, rumble_off=True))

    def test_duty_guard_flag_and_validation(self):
        nodes = [{'app': 'Moonlight', 'serial': 10}]
        self.assertNotIn('--duty-guard', build_command(self.profile(), nodes))
        self.assertIn('--duty-guard', build_command(dict(self.profile(), duty_guard=True), nodes))
        self.assertIn('--duty-guard', build_command(self.profile(), nodes, duty_guard=True))
        with self.assertRaises(ValueError):
            build_command(dict(self.profile(), duty_guard='yes'), nodes)

    def test_voice_vad_flag_and_validation(self):
        nodes = [{'app': 'Moonlight', 'serial': 10}]
        self.assertNotIn('--voice-vad', build_command(self.profile(), nodes))
        self.assertIn('--voice-vad', build_command(dict(self.profile(), voice_vad=True), nodes))
        self.assertIn('--voice-vad', build_command(self.profile(), nodes, voice_vad=True))
        with self.assertRaises(ValueError):
            build_command(dict(self.profile(), voice_vad='yes'), nodes)

    def test_preset_overrides_are_project_relative(self):
        nodes = [{'app': 'Moonlight', 'serial': 10}]
        cmd = build_command(self.profile(), nodes, grip_preset=__file__)
        self.assertEqual(cmd[cmd.index('--preset') + 1], __file__)
        with self.assertRaises(ValueError):
            build_command(self.profile(), nodes, grip_preset='/nope')
        trigger = build_command(self.trigger_profile(), nodes, trigger_preset=__file__)
        self.assertEqual(trigger[trigger.index('--trigger-preset') + 1], __file__)
        auto = build_command(self.profile(), nodes, auto_gain=__file__)
        self.assertEqual(auto[auto.index('--auto-gain') + 1], __file__)

    def test_rejects_unsafe_trigger_fields(self):
        nodes = [{'app': 'Moonlight', 'serial': 10}]
        for change in ({'trigger_preset': '/nonexistent'}, {'trigger_gain': float('nan')},
                       {'trigger_gain': True}, {'trigger_gain': 0.0}, {'trigger_mode': 'nope'},
                       {'trigger_sample_cap': 0.07}, {'trigger_output': 'yes'},
                       {'pressure_linked': 'yes'}):
            with self.assertRaises(ValueError):
                build_command(dict(self.trigger_profile(), **change), nodes)


if __name__ == '__main__': unittest.main()
