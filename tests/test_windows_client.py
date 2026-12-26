# SPDX-License-Identifier: GPL-3.0-or-later
import struct
from contextlib import nullcontext, closing
import os
import subprocess
import time
import threading
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import zlib

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root/'windows'), str(root/'tools')]
from win_hid import Controller, admitted, snapshot, select_path, DeviceMissing
from win_client import supervise, play
from win_dsp import DspFeed, HEADER
from session_errors import SessionError
from trigger_route import encode, MUTE, LEFT, RIGHT, TriggerRouter
from win_pipe import TriggerPressure, PipeConsumer
from pcm_output import deliver_pcm
from pcm_grip_map import PcmFeed
from motor_transport import live_report_allowed


class FakeHid:
    ram = bytes([2]) + bytes(63)
    pending = b''

    def __init__(self):
        self.writes = []

    def read(self, size, timeout):
        assert timeout > 0
        data, self.pending = self.pending, b''
        return data

    def write(self, report):
        self.writes.append(report)
        command = report[3]
        if command in (0x53, 0x57):
            return len(report)
        if command == 0xa3:
            if report[5]:
                data = struct.pack('<4BHI', 1, 0, 6, 0, 64, zlib.crc32(self.ram))
            else:
                i = report[7]
                data = struct.pack('<4BHBB', 0, 0, 6, 0, 64, i, 16) + self.ram[i*16:i*16+16]
        else:
            info = bytes([153, 1]) + bytes(8) + bytes.fromhex('9086') + bytes(12) + b'\x9f'
            data = b'\1\0' + {1: info, 4: b'X'*16, 0xa1: bytes(11)}[command]
        reply = (b'\x5a\xa5' + bytes([command]) + data).ljust(31, b'\0')
        self.pending = reply + bytes([sum(reply[2:]) & 255])
        return len(report)


class MockPipe:
    source = 'pcm'
    connected = True
    pressure = None

    def __init__(self):
        self.now = 100.
        self.stats = {'accepted': 0, 'rejected': 0}
        self.feed = PcmFeed(.3)
        self.resets = 0

    def poll(self, timeout=0):
        self.now += timeout
        self.stats['accepted'] += 1
        self.feed.ready = [(.1, .1)] * 24

    def discard_pending(self):
        self.resets += 1
        self.feed.reset_mapping()


class DiagnosticTests(unittest.TestCase):
    def test_stream_history_distinguishes_server_close_from_quit(self):
        from win_observe import stream_ends
        lines = [
            '00:00:53 - SDL Info (0): Starting control stream...',
            '00:01:03 - SDL Info (0): Received first audio packet after 9800 ms',
            '00:01:22 - SDL Info (0): Server notified termination reason: 0x80030023',
            '00:01:22 - SDL Error (0): Connection terminated: 0',
            '00:01:22 - SDL Info (0): Quit event received',
            '00:01:39 - SDL Info (0): Starting control stream...',
            '00:01:45 - Qt Info: private host metadata',
            '00:02:04 - SDL Info (0): Quit event received',
        ]
        self.assertEqual(list(stream_ends(lines)), [
            dict(duration_s=29, server_code='0x80030023', first_audio_ms=9800),
            dict(duration_s=25, server_code=None, first_audio_ms=None),
        ])

    def test_observe_resets_session_counts(self):
        from win_observe import snapshot as observe
        pipe = SimpleNamespace(dsp=True, connected=True, stream_active=True, stream_serial=3,
                               pad_instance=6, stats=dict(dsp_packets=149, dsp_signal=25, reject_reasons={}))
        start = pipe.stats.copy()
        self.assertEqual(observe(pipe, start)['session_status'], 'no_packets')
        pipe.stats['dsp_packets'] += 10
        self.assertEqual(observe(pipe, start)['session_status'], 'silent')
        pipe.stats['dsp_signal'] += 1
        end = observe(pipe, start)
        self.assertEqual(end['session_status'], 'signal')
        self.assertEqual((end['session_packets'], end['session_nonzero']), (10, 1))

    @unittest.skipUnless(os.name == 'nt' and (root/'probe.exe').exists(), 'Windows pipe fixture')
    def test_observe_without_controller(self):
        from win_observe import monitor
        for dsp in (None, 'game'):
            with self.subTest(dsp=dsp), closing(PipeConsumer(.3, triggers=True, dsp=dsp)) as pipe:
                env = pipe.environment()
                self.assertEqual(env['XHAPTICS_FEEDBACK_OBSERVE_ONLY'], '1')
                samples = []
                with subprocess.Popen([str(root/'probe.exe')], env=env) as child:
                    pipe.child = child
                    self.assertEqual(monitor(pipe, samples.append), 0)
                last = samples[-1]
                self.assertEqual(last['accepted'], 0 if dsp else 12)
                self.assertEqual(last['nonzero_packets'], 0)
                self.assertEqual(last['dsp_packets'], 8 if dsp else 0)
                self.assertEqual(last['rejected'], 0)
                self.assertEqual(last['pressure_events'], 1)
                self.assertLess(len(pipe.feed.ready), 8)

    def test_silence_nonzero_and_gap_use_current_window(self):
        from win_diagnostics import Monitor
        pipe = MockPipe()
        totals = dict(reports_sent=0, nonzero_reports=0)
        with patch('win_diagnostics.time.perf_counter', side_effect=[0, 0, .5, 1, 1.5, 2]):
            monitor = Monitor()
            monitor.sample(pipe, 'active', {}, totals)
            pipe.stats.update(accepted=10, nonzero_packets=6)
            data = monitor.sample(pipe, 'active', dict(reports_sent=62, nonzero_reports=4,
                                                       max_send_ms=3.1251, max_host_lateness_ms=2), totals)
            self.assertEqual(data['rate'], 124)
            self.assertEqual((data['send_peak'], data['peak']), (3.13, 2))
            self.assertEqual(data['title'], '已写入非零帧')
            pipe.stats['accepted'] += 10
            data = monitor.sample(pipe, 'active', dict(reports_sent=125, nonzero_reports=4), totals)
            self.assertEqual(data['send_peak'], 3.13)
            self.assertEqual(data['title'], 'PCM 数据全零')
            pipe.source = 'rumble'
            data = monitor.sample(pipe, 'active', dict(reports_sent=188, nonzero_reports=6), totals)
            self.assertEqual(data['title'], '普通震动回退')
            data = monitor.sample(pipe, 'active', dict(reports_sent=188, nonzero_reports=6), totals)
            self.assertEqual(data['title'], '未写入输出帧')

    def test_dsp_silence_and_failure_reasons(self):
        from win_diagnostics import diagnose
        def reason(source, **delta):
            return diagnose('active', True, source, True, 'off', delta, False)[0]
        self.assertEqual(reason('waiting', rumble=1), '仅收到普通震动事件')
        self.assertEqual(reason('waiting', rejected=1), '反馈被拒收')
        self.assertEqual(reason('waiting'), '没有 DSP 音频')
        self.assertEqual(reason('dsp', packets=12, reports=62), '输入为静音')
        self.assertEqual(reason('dsp', packets=12, signal=10, reports=62), '输出为零')
        self.assertEqual(reason('dsp_mix', packets=12, reports=62), '输出为零')

    def test_events_bounded_and_timeout_peak_retained(self):
        from win_diagnostics import Monitor
        pipe, monitor = MockPipe(), Monitor()
        for i in range(40):
            pipe.source = 'pcm' if i % 2 else 'rumble'
            data = monitor.sample(pipe, 'active', {'max_host_lateness_ms': 9}, dict(reports_sent=i, nonzero_reports=0))
        self.assertEqual(len(data['events']), 20)
        self.assertEqual(data['peak'], 9)
        late = monitor.sample(pipe, 'active', dict(stop_reason='scheduler_late',max_host_lateness_ms=25.12),
                              dict(reports_sent=40, nonzero_reports=0))
        self.assertEqual(late['events'][0][1], '调度超时')
        self.assertEqual(late['peak'], 25.12)
        self.assertNotIn('pid', late)


class Recovery(unittest.TestCase):
    def test_short_test_limits_output_and_releases_device(self):
        hid = FakeHid()
        with patch('win_client.current_path', return_value=b'a'), \
             patch('win_client.controller', return_value=nullcontext(Controller(hid))) as opened, \
             patch('win_client.time.perf_counter', side_effect=lambda: self.pipe.now):
            supervise(self.pipe, self.baseline, False, .3, 1, self.stop.is_set, seconds=1)
        opened.assert_called_once()
        self.assertTrue(1 <= self.pipe.now - 100 < 1.1)
        self.assertTrue(any(r[3] == 0x57 for r in hid.writes))

    def setUp(self):
        self.pipe = MockPipe()
        self.stop = threading.Event()
        self.baseline = snapshot(Controller(FakeHid()))
        self.events = []

    def supervise(self):
        with patch('win_client.time.perf_counter', side_effect=lambda: self.pipe.now):
            supervise(self.pipe, self.baseline, False, .3, 1, self.stop.is_set,
                      lambda **data: self.events.append(data))

    def test_missing_disconnect_and_fresh_admission(self):
        first, second = FakeHid(), FakeHid()
        original = first.write
        def write(report):
            if report[3] == 0x57 and any(v != 128 for v in report[7:31:3]):
                raise OSError('disconnected')
            return original(report)
        first.write = write
        opened = [nullcontext(Controller(hid)) for hid in (first, second)]
        calls = []
        def stream(pipe, seconds, stopped, result, emit, **opts):
            self.assertFalse(stopped())
            calls.append(opts['duty'])
            self.assertEqual(len(calls), pipe.resets)
            emit(encode([(.1, .1)]*8, MUTE, [0]*8))
            self.stop.set()
        with patch('win_client.current_path', side_effect=[DeviceMissing(), b'a', b'b']), \
             patch('win_client.controller', side_effect=opened) as open_device, \
             patch('win_client.deliver_pcm', side_effect=stream):
            self.supervise()
        self.assertEqual(open_device.call_count, 2)
        self.assertEqual(self.pipe.resets, 2)
        self.assertIs(calls[0], calls[1])
        self.assertTrue(any(e['phase']=='no_device' for e in self.events))
        self.assertTrue(any(e['phase']=='recovering' for e in self.events))
        self.assertEqual(self.events[-1]['reconnects'], 1)
        self.assertTrue(any(r[3] == 4 for r in second.writes))
        self.assertFalse(any(r[3] == 0x53 and r[5:8] == bytes.fromhex('011200') for r in first.writes))
        self.assertTrue(any(r[3] == 0x53 and r[5:8] == bytes.fromhex('011200') for r in second.writes))

    @unittest.skipUnless(os.name == 'nt' and (root/'probe.exe').exists(), 'Windows pipe fixture')
    def test_real_pipe_drains_without_hid(self):
        with closing(PipeConsumer(.1, triggers=True)) as pipe:
            with subprocess.Popen([str(root/'probe.exe')], env=pipe.environment()) as child:
                pipe.child = child
                deadline = time.perf_counter()+4
                def done():
                    return pipe.stats['accepted'] == 12 or child.poll() is not None or time.perf_counter() >= deadline
                with patch('win_client.current_path', side_effect=DeviceMissing()), \
                     patch('win_client.controller') as opening:
                    supervise(pipe, self.baseline, True, .3, 1, done,
                              lambda **data: self.events.append(data))
                opening.assert_not_called()
                self.assertEqual(pipe.stats['accepted'], 12)
                self.assertEqual(pipe.stats['rumble_events'], 1)
                self.assertEqual(pipe.stats['pressure_events'], 1)
                self.assertEqual(self.events[-1]['phase'], 'no_device')
                self.assertEqual(child.wait(timeout=2), 0)

    def test_stream_end_releases_device_and_rechecks_on_restart(self):
        first, second = FakeHid(), FakeHid()
        opened = [nullcontext(Controller(hid)) for hid in (first, second)]
        pipe = self.pipe
        pipe.stream_serial, pipe.stream_active = 1, True
        original_poll = pipe.poll
        duties = []

        def poll(timeout):
            if not pipe.stream_active:
                self.assertTrue(any(r[3] == 0x53 and r[5:8] == bytes.fromhex('011200')
                                    for r in first.writes))
                pipe.stream_serial, pipe.stream_active = 3, True
            original_poll(timeout)

        def stream(pipe, seconds, stopped, result, emit, **opts):
            self.assertFalse(stopped())
            duties.append(opts['duty'])
            self.assertEqual(len(duties), pipe.resets)
            if len(duties) == 1:
                result['reports_sent'] = 10
                pipe.stream_serial, pipe.stream_active = 2, False
                pipe.feed.reset_mapping()
                self.assertTrue(stopped())
            else:
                self.stop.set()

        pipe.poll = poll
        with patch('win_client.current_path', return_value=b'a'), \
             patch('win_client.controller', side_effect=opened) as devices, \
             patch('win_client.deliver_pcm', side_effect=stream):
            self.supervise()
        self.assertEqual(devices.call_count, 2)
        self.assertIs(duties[0], duties[1])
        self.assertTrue(any(e['phase'] == 'stream_idle' for e in self.events))
        self.assertEqual(self.events[-1]['reports'], 10)

    @unittest.skipUnless(os.name == 'nt' and (root/'probe.exe').exists(), 'Windows pipe fixture')
    def test_two_streams_same_windows_process(self):
        with closing(PipeConsumer(.1, triggers=True)) as pipe:
            env = dict(pipe.environment(), XHAPTICS_PROBE_RECONNECT='1')
            with subprocess.Popen([str(root/'probe.exe')], env=env) as child:
                pipe.child = child
                deadline = time.perf_counter() + 5
                states = []
                while pipe.stream_serial != 4 and time.perf_counter() < deadline:
                    before = pipe.stream_serial
                    pipe.poll(.003)
                    if pipe.stream_serial != before:
                        states.append(pipe.stream_active)
                        self.assertEqual(pipe.source, 'waiting')
                        self.assertFalse(pipe.feed.ready)
                        self.assertIsNone(pipe.rumble)
                        self.assertIsNone(pipe.sources.last_pcm_ns)
                        self.assertEqual(pipe.pressure.values, (0, 0))
                self.assertEqual(states, [True, False, True, False])
                pipe.poll(.01)
                self.assertEqual(pipe.stats['pressure_events'], 2)
                self.assertEqual(pipe.stats['accepted'], 2)
                self.assertEqual(pipe.stats['rumble_events'], 2)
                self.assertEqual(pipe.stats['rejected'], 0)
                self.assertEqual(child.wait(timeout=2), 0)

    def test_dsp_boundaries_during_discard(self):
        pipe = PipeConsumer.__new__(PipeConsumer)
        pipe._init_mapping(.3, 'hard', True)
        pipe.child, pipe.player = SimpleNamespace(pid=42), 0
        pipe.pressure = TriggerPressure()
        pipe.feed = pipe.dsp = DspFeed(.3, 'game', 'overlay')
        marker = lambda serial, pid=42: pipe.boundary_packet.pack(b'XHST', 1, 0, 0, 0, pid, serial)
        self.assertFalse(pipe._boundary(marker(1, 43)))
        pipe.feed.ready = [(.1, .1)]*24
        pipe.receive = iter([marker(2), None]).__next__
        pipe.discard_pending()
        self.assertFalse(pipe.stream_active)
        self.assertEqual(pipe.stream_serial, 2)
        self.assertFalse(pipe.feed.ready)
        self.assertFalse(pipe._boundary(marker(2)))
        self.assertFalse(pipe._boundary(marker(1)))

    def test_pad_sleep_reacquire_and_manual_reopen(self):
        handles = [FakeHid() for _ in range(3)]
        manual = threading.Event()
        pipe = self.pipe
        pipe.pad_instance, pipe.pad_epoch = 42, 1
        original = pipe.poll
        calls = []

        def poll(timeout):
            if pipe.pad_instance == -1:
                pipe.pad_instance, pipe.pad_epoch = 43, 3
            original(timeout)

        def stream(pipe, seconds, stopped, result, emit, **opts):
            self.assertFalse(stopped())
            calls.append(opts['duty'])
            if len(calls) == 1:
                pipe.pad_instance, pipe.pad_epoch = -1, 2
                pipe.feed.reset_mapping()
            elif len(calls) == 2:
                manual.set()
            else:
                self.stop.set()
            self.assertTrue(stopped())

        pipe.poll = poll
        with patch('win_client.current_path', return_value=b'a'), \
             patch('win_client.controller', side_effect=[nullcontext(Controller(h)) for h in handles]), \
             patch('win_client.deliver_pcm', side_effect=stream):
            supervise(pipe, self.baseline, False, .3, 1, self.stop.is_set,
                      lambda **data: self.events.append(data), manual)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(d is calls[0] for d in calls))
        self.assertFalse(manual.is_set())
        self.assertTrue(any(e['phase'] == 'pad_idle' for e in self.events))
        self.assertEqual(self.events[-1]['reconnects'], 2)
        self.assertEqual(pipe.resets, 4)
        for h in handles:
            self.assertTrue(any(r[3] == 0x53 and r[5:8] == bytes.fromhex('011200') for r in h.writes))

    def test_pad_state_validity_and_unchanged_heartbeat(self):
        pipe = PipeConsumer.__new__(PipeConsumer)
        pipe._init_mapping(.3, 'hard', True)
        pipe.child, pipe.player = SimpleNamespace(pid=42), 0
        pipe.pressure = None
        pipe.feed = pipe.dsp = DspFeed(.3, 'game', 'overlay')
        packet = lambda instance, stamp, pid=42: pipe.pad_packet.pack(b'XHPD', 1, 0, 0, instance, pid, stamp)
        now = 1_000_000_000
        self.assertFalse(pipe._pad_state(packet(42, now, 91), now))
        self.assertFalse(pipe._pad_state(packet(42, now-500_000_001), now))
        self.assertTrue(pipe._pad_state(packet(42, now), now))
        pipe.feed.ready = [(.1, .1)]*24
        self.assertFalse(pipe._pad_state(packet(-1, now), now))
        self.assertFalse(pipe._pad_state(packet(42, now+1), now+1))
        self.assertEqual(len(pipe.feed.ready), 24)
        self.assertTrue(pipe._pad_state(packet(43, now+2), now+2))
        self.assertFalse(pipe.feed.ready)
        self.assertEqual(pipe.pad_epoch, 2)

    @unittest.skipUnless(os.name == 'nt' and (root/'probe.exe').exists(), 'Windows pipe fixture')
    def test_pad_wake_windows_pipe(self):
        with closing(PipeConsumer(.1, triggers=True, dsp='game')) as pipe:
            env = dict(pipe.environment(), XHAPTICS_PROBE_WAKE='1')
            with subprocess.Popen([str(root/'probe.exe')], env=env) as child:
                pipe.child = child
                states = []
                deadline = time.perf_counter() + 3
                while pipe.stats.get('pressure_events', 0) < 2 and time.perf_counter() < deadline:
                    before = pipe.pad_epoch
                    pipe.poll(.003)
                    if before != pipe.pad_epoch:
                        states.append(pipe.pad_instance)
                        self.assertEqual(pipe.pressure.values, (0, 0))
                self.assertEqual(states, [42, -1, 43])
                self.assertEqual(pipe.pressure.values, (11, 22))
                self.assertEqual(pipe.stats['rejected'], 0)
                self.assertEqual(child.wait(timeout=2), 0)

    def test_ambiguous_device_does_not_retry(self):
        with patch('win_client.current_path', side_effect=ValueError('ambiguous')) as scan:
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                self.supervise()
        scan.assert_called_once()

    def test_cancel_wait_has_no_reopen(self):
        self.pipe.poll = lambda timeout: self.stop.set()
        with patch('win_client.current_path', side_effect=DeviceMissing()) as scan, \
             patch('win_client.controller') as open_device:
            self.supervise()
        scan.assert_called_once()
        open_device.assert_not_called()

    def test_wrong_uuid_is_terminal(self):
        self.baseline['uid_before'] = 'a'*32
        hid = FakeHid()
        with patch('win_client.current_path', return_value=b'a'), \
             patch('win_client.controller', return_value=nullcontext(Controller(hid))) as opening:
            with self.assertRaises(SessionError):
                self.supervise()
        opening.assert_called_once()
        self.assertFalse(any(r[3] in (0x53, 0x57) for r in hid.writes))

    def test_no_initialization_without_fresh_feedback(self):
        hid = FakeHid()
        self.pipe.feed.ready = [(.1, .1)] * 24
        self.pipe.poll = lambda timeout: self.stop.set()
        with patch('win_client.current_path', return_value=b'a'), \
             patch('win_client.controller', return_value=nullcontext(Controller(hid))):
            self.supervise()
        self.assertEqual(self.pipe.resets, 1)
        self.assertFalse(any(r[3] in (0x53, 0x57) for r in hid.writes))

    def test_exit_race_and_abnormal_exit(self):
        for code, message in ((0, None), (17, '退出码 17'), (None, '反馈管道已断开')):
            with self.subTest(code=code), patch('win_client.check_client'), \
                 patch('win_client.baseline_file') as path, patch('win_client.PipeConsumer') as pipe, \
                 patch('win_client.subprocess.Popen') as launch, \
                 patch('win_client.supervise', side_effect=BrokenPipeError):
                path.return_value.read_text.return_value = '{}'
                pipe.return_value.connected = True
                child = launch.return_value
                child.returncode = code
                if code is None:
                    child.wait.side_effect = subprocess.TimeoutExpired('Moonlight', .5)
                with self.assertRaisesRegex(RuntimeError, message) if message else nullcontext():
                    play(Path('Moonlight.exe'), .3, False, .3, 1, stop=self.stop)
                child.wait.assert_called_once_with(timeout=.5)
                child.terminate.assert_not_called()
                pipe.return_value.close.assert_called_once()

    def test_pipe_error_does_not_retry_hid(self):
        def failed(timeout):
            raise BrokenPipeError()
        self.pipe.poll = failed
        with patch('win_client.current_path', return_value=b'a') as scan:
            with self.assertRaises(BrokenPipeError):
                self.supervise()
        scan.assert_called_once()


class DspTests(unittest.TestCase):
    def test_audio_channels_and_transfer_switches(self):
        now = time.perf_counter_ns()
        feed = DspFeed(.3, 'game', 'overlay', options=dict(grip_output=False, rumble_trigger=False))
        feed.enqueue([(.3, -.3)]*8, now, now)
        self.assertEqual(feed.take(8), [(0., 0.)]*8)
        triggers, sides = feed.trigger_block(.3, 1)
        self.assertTrue(any(l and r for l, r in triggers))
        self.assertEqual(sides, (False, False))
        self.assertEqual(len(feed.mapping_stats()['source_blocks']), 2)

    def test_voice_gate_affects_both_outputs_and_expires(self):
        feed = DspFeed(.3, 'game', 'off', options=dict(voice_vad=True, voice_profile='strong'))
        now = time.perf_counter()
        for _ in range(2):
            feed.voice_gate.apply(1, now)
        feed.enqueue([(.2, .2)]*8, now*1e9, now*1e9)
        grips = feed.take(8)
        triggers, _ = feed.trigger_block(.3, 1)
        self.assertAlmostEqual(feed.voice_gain, .03)
        self.assertEqual(grips, triggers)
        self.assertEqual(feed.voice_gate.gain_at(now+.26), 1)

    def packet(self, now, seq=1):
        return HEADER.pack(b'XHDA', 1, 0, 24, 42, seq, now) + struct.pack('<hh', 8192, -8192)*24

    def test_age_pid_format_sequence_and_reset(self):
        feed = DspFeed(.3, 'game', 'off')
        now = time.perf_counter_ns()
        for raw in (self.packet(now)[:-1], self.packet(now-100000001), self.packet(now+1)):
            self.assertFalse(feed.push(raw, 42, 0, now))
        self.assertFalse(feed.push(self.packet(now), 43, 0, now))
        self.assertFalse(feed.push(self.packet(now), 42, 1, now))
        for seq in (4294967295, 0, 1):
            self.assertTrue(feed.push(self.packet(now,seq), 42, 0, now))
        self.assertFalse(feed.push(self.packet(now), 42, 0, now))
        self.assertEqual(len(feed.ready), 48)
        self.assertEqual(feed.update(now+100000001, None), 'waiting')
        self.assertFalse(feed.ready)
        self.assertEqual(feed.take(8), [(0., 0.)]*8)

    def test_fresh_packet_does_not_extend_old_audio(self):
        feed = DspFeed(1, 'game', 'off')
        now = 1_000_000_000
        self.assertTrue(feed.push(self.packet(now-99_000_000), 42, 0, now))
        self.assertTrue(feed.push(self.packet(now, 2), 42, 0, now))
        self.assertFalse(feed.push(self.packet(now-1, 3), 42, 0, now))
        with patch('win_dsp.time.perf_counter_ns', return_value=now+2_000_000):
            self.assertEqual(feed.take(8), [(.25, -.25)]*8)
        self.assertEqual(feed.dropped, 24)
        self.assertEqual(feed.diagnostics()['buffer_ms'], 16)
        self.assertEqual(len(feed.ready), 16)

    def test_recovery_skips_native_prefill_and_counts_each_gap_once(self):
        feed = DspFeed(1, 'movie', 'overlay')
        now = time.perf_counter_ns()
        feed.push(self.packet(now), 42, 0, now)
        feed.take(8)
        feed.trigger_block(1, 1)
        now += 110_000_000
        for i in range(3):
            feed.update(now+i*8_000_000, (65535, 0, now+250_000_000))
        self.assertEqual(len(feed.ready), 24)
        self.assertEqual(feed.diagnostics(), {'buffer_ms': 0, 'interruptions': 1, 'underruns': 0})
        now += 24_000_000
        feed.push(self.packet(now, 2), 42, 0, now)
        feed.update(now, None)
        self.assertEqual(len(feed.ready), 24)
        self.assertGreater(feed.take(8)[0][0], 0)
        self.assertEqual(feed.update(now+110_000_000, None), 'waiting')
        self.assertEqual(feed.take(8), [(0., 0.)]*8)
        self.assertEqual(feed.trigger_block(1, 1)[0], [(0., 0.)]*8)
        self.assertEqual(feed.interruptions, 2)
        self.assertEqual(feed.underruns, 0)

    def test_rumble_stop_in_audio_batch_preserves_new_samples(self):
        pipe = PipeConsumer.__new__(PipeConsumer)
        pipe._init_mapping(.3, 'hard', True)
        pipe.child = SimpleNamespace(pid=42)
        pipe.player, pipe.direct = 0, True
        pipe.dsp = pipe.feed = DspFeed(.3, 'game', 'overlay')
        pipe.sources.current = 'rumble'
        now = time.perf_counter_ns()
        pipe.receive = iter([self.packet(now), b'{}', None]).__next__
        event = dict(low=0, high=0, expiry_monotonic_ns=now)
        with patch('pcm_live_consumer.validate_grip_event', return_value=event):
            self.assertEqual(pipe.poll(), 2)
        self.assertEqual(pipe.source, 'dsp')
        self.assertEqual(len(pipe.feed.ready), 24)

    def test_per_side_priority_and_independent_gains(self):
        for policy in ('off','overlay','native_first','audio_first'):
            feed = DspFeed(.1, 'game', policy)
            now = time.perf_counter_ns()
            feed.push(self.packet(now), 42, 0, now)
            feed.update(now, (65535, 0, now+250000000))
            samples = feed.take(8)
            triggers, sides = feed.trigger_block(.4, 1)
            self.assertEqual(sides, (policy in ('overlay','native_first'), False))
            self.assertAlmostEqual(samples[1][1], -.025)
            self.assertAlmostEqual(triggers[1][1], -.1)
            if policy in ('off','audio_first'):
                self.assertAlmostEqual(samples[1][0], .025)
            elif policy == 'native_first':
                self.assertEqual(samples[0][0], 0)
            else:
                self.assertGreater(samples[1][0], .025)

    def test_modes_transfer_cap_and_release(self):
        for mode in ('music','game','movie'):
            feed = DspFeed(1, mode, 'overlay')
            now = time.perf_counter_ns()
            feed.push(self.packet(now), 42, 0, now)
            feed.update(now, (65535, 0, now+250000000))
            pipe = SimpleNamespace(feed=feed, source='dsp_mix', stats={}, poll=lambda timeout: None)
            frames = []
            deliver_pcm(pipe, 1, lambda: bool(frames), {}, emit=frames.append, dsp_feed=feed,
                        trigger_enabled=True, pressure=SimpleNamespace(poll=lambda: (255,0)),
                        trigger_mode='stereo', trigger_router=TriggerRouter(), trigger_gain=1,
                        rumble_trigger_multiplier=4)
            frame, = frames
            self.assertTrue(live_report_allowed(bytes([0]) + frame))
            self.assertEqual(frame[4]&3, LEFT)
            self.assertTrue(all(x==128 for x in frame[6:29:3]))
            self.assertTrue(any(x!=128 for x in frame[7:29:3]))
            feed.reset_mapping()
            self.assertEqual(feed.take(8), [(0.,0.)]*8)



class SpectralTests(unittest.TestCase):
    def test_hpss_mapping_and_native_prefill(self):
        now = time.perf_counter_ns()
        feed = DspFeed(.4, 'game', 'off')
        feed.enqueue([(.1, -.1, -.6, .6)] * 8, now, now)
        grips = feed.take(8)
        triggers, sides = feed.trigger_block(.25, 1)
        self.assertAlmostEqual(grips[0][0], .04)
        self.assertAlmostEqual(triggers[0][0], -.15)
        self.assertEqual(sides, (False, False))
        feed.reset_mapping()
        self.assertEqual(feed.take(8), [(0., 0.)]*8)
        self.assertEqual(feed.trigger_block(.25, 1)[0], [(0., 0.)]*8)

    def test_fullband_format_discontinuity_and_backlog(self):
        from win_hpss import Renderer, queue, deque
        worker = Renderer.__new__(Renderer)
        worker.seq = worker.last = None
        worker.epoch = 0
        worker.partial = bytearray()
        worker.results, worker.jobs = deque(maxlen=4), queue.Queue(1)
        now = time.perf_counter_ns()
        def packet(seq):
            return HEADER.pack(b'XH48', 1, 0, 256, 42, seq, now) + bytes(1024)
        self.assertFalse(worker.push(packet(1), 41, 0, now))
        self.assertFalse(worker.push(packet(1), 42, 0, now+100_000_001))
        self.assertTrue(worker.push(packet(1), 42, 0, now))
        self.assertFalse(worker.push(packet(1), 42, 0, now))
        self.assertTrue(worker.push(packet(3), 42, 0, now))
        self.assertEqual(len(worker.partial), 1024)
        self.assertTrue(worker.push(packet(4), 42, 0, now))
        self.assertTrue(worker.push(packet(5), 42, 0, now))
        self.assertFalse(worker.push(packet(6), 42, 0, now))
        self.assertEqual(worker.epoch, 2)
        self.assertEqual(len(worker.partial), 0)

    @unittest.skipUnless(os.name == 'nt' and (root/'probe.exe').exists(), 'Windows pipe fixture')
    def test_hpss_pipe_and_shutdown(self):
        from win_hpss import Renderer
        with closing(PipeConsumer(.6, triggers=True, dsp='game',
                                  options=dict(voice_vad=True, voice_profile='balanced'))) as pipe:
            pipe.renderer = renderer = Renderer('hpss', voice='balanced')
            with subprocess.Popen([str(root/'probe.exe')], env=pipe.environment()) as child:
                pipe.child = child
                deadline = time.perf_counter() + 4
                samples = []
                while pipe.feed.received < 117 and time.perf_counter() < deadline:
                    pipe.poll(.002)
                    while len(pipe.feed.ready) >= 8:
                        grips = pipe.feed.take(8)
                        triggers, _ = pipe.feed.trigger_block(.3, 1)
                        samples.extend(zip(grips, triggers))
                self.assertEqual(pipe.stats['dsp_packets'], 24)
                self.assertEqual(pipe.stats['rejected'], 0)
                self.assertEqual(pipe.feed.received, 117)
                self.assertGreater(pipe.feed.voice_gate.updates, 0)
                self.assertTrue(any(l and t and l != t for (l, _), (t, _) in samples))
                self.assertTrue(all(r == u == 0 and abs(l) <= .30 and abs(t) <= .30
                                    for (l, r), (t, u) in samples))
                self.assertEqual(child.wait(timeout=2), 0)
            renderer.process.kill()
            renderer.process.wait(timeout=2)
            renderer.thread.join(1)
            with self.assertRaises(RuntimeError):
                renderer.drain(pipe.feed, time.perf_counter_ns())
        self.assertFalse(renderer.thread.is_alive())


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.pipe = PipeConsumer.__new__(PipeConsumer)
        self.pipe._init_mapping(.3, 'hard', True)
        self.pipe.dsp = self.pipe.feed = DspFeed(.3, 'game', 'off')
        self.pipe.sources.current = 'dsp'
        self.pipe.receive = lambda: None

    def test_wait_only_spins_inside_final_guard(self):
        with patch('win_pipe.time') as clock:
            clock.perf_counter.side_effect = [0., .002, .0025, .0029, .003]
            clock.perf_counter_ns.return_value = 3_000_000
            self.assertEqual(self.pipe.poll_until(.003), 0)
            waits = [call.args[0] for call in clock.sleep.call_args_list]
            self.assertEqual(len(waits), 2)
            self.assertAlmostEqual(waits[0], .002)
            self.assertAlmostEqual(waits[1], .001 - self.pipe.guard)

    def test_waiting_and_admission_never_spin(self):
        with patch.object(self.pipe, '_poll') as poll:
            self.pipe.sources.current = 'waiting'
            self.pipe.poll_until(1.)
            poll.assert_called_once_with(1., 8, 0.)
            self.pipe.sources.current = 'pcm'
            self.pipe.poll(timeout=.005)
            self.assertEqual(poll.call_args.args[-1], 0.)

    def test_idle_backoff_keeps_active_polling(self):
        self.pipe.connected = False
        with patch.object(self.pipe, '_poll') as poll:
            self.pipe.poll(.010)
            self.assertEqual(poll.call_args.args[-1], .010)
            self.pipe.connected = True
            self.pipe.poll(.010)
            self.assertEqual(poll.call_args.args[-1], .004)
            self.pipe.pad_instance = -1
            self.pipe.poll(.020)
            self.assertEqual(poll.call_args.args[-1], .010)
            for timeout in (.005, .008, 0.):
                self.pipe.poll(timeout)
                self.assertEqual(poll.call_args.args[1:], (8, 0.))

    def test_pipe_cleanup_only_once(self):
        self.pipe.handle = 7
        self.pipe.connected = True
        calls = []
        self.pipe.release = calls.append
        self.pipe.close()
        self.pipe.close()
        self.assertEqual(calls, [7])
        self.assertFalse(self.pipe.connected)

    def test_late_deadline_returns_without_sleep(self):
        with patch('win_pipe.time.sleep') as sleep:
            self.assertEqual(self.pipe.poll_until(time.perf_counter() - .01), 0)
            sleep.assert_not_called()


class WindowsClient(unittest.TestCase):
    def test_trigger_tail_does_not_survive_expired_pressure(self):
        from win_processing import processors, GATE
        sensor = TriggerPressure()
        sensor.stamp = time.perf_counter_ns()
        motor = processors(dict(GATE, motor='hold'), sensor)['trigger_motors'][0]
        self.assertEqual(motor.step(100, 100), 1)
        self.assertEqual(motor.step(105, 0), 1)
        sensor.clear()
        self.assertEqual(motor.step(110, 0), 0)
        sensor.stamp = time.perf_counter_ns()
        self.assertEqual(motor.step(115, 0), 0)

    def test_pressure_rejects_other_players_stale_and_replayed(self):
        sensor = TriggerPressure()
        now = 500_000_000

        def packet(stamp=now, player=0, pid=123):
            return sensor.packet.pack(b'XHTP', 1, player, 255, 48, pid, stamp)

        for invalid, reason in ((packet()[:-1], 'pressure_size'), (packet(now + 1), 'pressure_future'),
                                (packet(now - 150_000_001), 'pressure_stale'),
                                (packet(player=1), 'pressure_header'), (packet(pid=22), 'pressure_header')):
            self.assertFalse(sensor.update(invalid, 123, 0, now))
            self.assertEqual(sensor.rejection, reason)
        self.assertTrue(sensor.update(packet(), 123, 0, now))
        self.assertIsNone(sensor.rejection)
        self.assertFalse(sensor.update(packet(), 123, 0, now))
        self.assertEqual(sensor.rejection, 'pressure_sequence')
        with patch('win_pipe.time.perf_counter_ns', return_value=now + 80_000_000):
            self.assertEqual(sensor.poll(), (255, 48))
        with patch('win_pipe.time.perf_counter_ns', return_value=now + 150_000_001):
            self.assertEqual(sensor.poll(), (0, 0))

    def test_trigger_setup_and_cleanup(self):
        hid = FakeHid()
        ctrl = Controller(hid)
        result = {'cleanup_errors': []}
        with admitted(ctrl, snapshot(ctrl), result, triggers=True) as session, session.output():
            pass
        modes = [r[5:10] for r in hid.writes if r[3] == 0x53]
        self.assertEqual(modes[0], bytes.fromhex('0102030040'))
        self.assertIn(bytes.fromhex('0102000000'), modes)
        self.assertTrue(result['runtime_replay_writes_completed'])

    def test_pcm_single_channel_to_grip_and_matching_trigger(self):
        # Start before the 48 kHz FIR mapper so cross-channel leakage is visible.
        for side in (LEFT, RIGHT):
            for pressed in (None, LEFT, RIGHT):
                with self.subTest(side=side, pressed=pressed):
                    feed = PcmFeed(.3)
                    feed.push_frames([(32767, 0) if side == LEFT else (0, 32767)] * 1920)
                    travel = tuple(255 if pressed == i else 0 for i in (LEFT, RIGHT))
                    pipe = SimpleNamespace(feed=feed, source='pcm', stats={}, poll=lambda timeout: None)
                    frames = []
                    deliver_pcm(pipe, 1, lambda: bool(frames), {}, emit=frames.append,
                                trigger_enabled=pressed is not None, trigger_mode='stereo',
                                pressure=SimpleNamespace(poll=lambda: travel) if pressed is not None else None,
                                trigger_router=TriggerRouter())
                    frame, = frames
                    self.assertTrue(live_report_allowed(bytes([0]) + frame))
                    self.assertEqual(frame[4] & 3, side if pressed == side else MUTE)
                    self.assertTrue(any(x != 128 for x in frame[6+side:29:3]))
                    self.assertEqual(frame[7-side:29:3], bytes([128])*8)
                    self.assertEqual(any(x != 128 for x in frame[5:29:3]), pressed == side)

    def test_pressure_to_wire(self):
        for source, left, right, multiplier, expected in (
                ('rumble', 255, 0, 4, LEFT), ('rumble', 0, 255, 1, RIGHT),
                ('rumble', 0, 0, 1, MUTE), ('rumble', 255, 0, 0, MUTE),
                ('pcm', 255, 0, 0, LEFT), ('pcm', 0, 255, 0, RIGHT)):
            with self.subTest(source=source, left=left, right=right, multiplier=multiplier):
                sensor = TriggerPressure()
                sensor.values = (left, right)
                sensor.stamp = 1000000
                feed = PcmFeed(.3)
                feed.ready = [(.2, .2)] * 24
                pipe = SimpleNamespace(feed=feed, source=source, stats={}, poll=lambda timeout: None)
                frames = []
                with patch('win_pipe.time.perf_counter_ns', return_value=1000001):
                    deliver_pcm(pipe, 1, lambda: bool(frames), {}, emit=frames.append,
                                trigger_enabled=True, pressure=sensor, trigger_router=TriggerRouter(),
                                trigger_mode='stereo', rumble_trigger_multiplier=multiplier)
                frame, = frames
                self.assertTrue(live_report_allowed(bytes([0]) + frame))
                self.assertEqual(frame[4] & 3, expected)
                self.assertEqual(frame[6] == 128, bool(left) and source == 'rumble')
                self.assertEqual(frame[7] == 128, bool(right) and source == 'rumble')
                self.assertEqual(frame[5] == 128, expected == MUTE)

    def test_single_verified_interface(self):
        node = dict(vendor_id=0x37d7, product_id=0x2502, usage_page=0xffa0, usage=1, path=b'pad')
        self.assertEqual(select_path([node]), b'pad')
        for nodes in ([], [node, node], [dict(node, usage=3)], [dict(node, product_id=0x6500)]):
            with self.assertRaises(ValueError):
                select_path(nodes)

    def test_snapshot_and_cleanup_on_error(self):
        hid = FakeHid()
        ctrl = Controller(hid)
        baseline = snapshot(ctrl)
        self.assertTrue(all(r[3] in (1, 4, 0xa1, 0xa3) for r in hid.writes))
        result = {'cleanup_errors': []}
        with self.assertRaisesRegex(RuntimeError, 'disconnect'):
            with admitted(ctrl, baseline, result) as session, session.output():
                session.send(encode([(.1, -.1)]*8, MUTE, [0]*8))
                raise RuntimeError('disconnect')
        self.assertTrue(result['runtime_replay_writes_completed'])
        self.assertFalse(result['cleanup_errors'])
        self.assertTrue(all(live_report_allowed(r) for r in hid.writes if r[3] == 0x57))
        self.assertTrue(all(r[5] == 1 for r in hid.writes if r[3] == 0x53))

    def test_wrong_identity_never_admitted(self):
        hid = FakeHid()
        ctrl = Controller(hid)
        with self.assertRaises(ValueError):
            with admitted(ctrl, dict(snapshot(ctrl), uid_before='0'*32), {'cleanup_errors': []}):
                self.fail('wrong UUID admitted')
        self.assertFalse(any(r[3] in (0x53, 0x57) for r in hid.writes))

    def test_short_write_is_terminal(self):
        hid = FakeHid()
        hid.write = lambda data: 1
        ctrl = Controller(hid)
        with self.assertRaises(OSError):
            snapshot(ctrl)
        with self.assertRaises(OSError):
            ctrl.check_connected()


if __name__ == '__main__':
    unittest.main()
