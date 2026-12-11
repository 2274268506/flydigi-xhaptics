# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline checks for tools/cap_ramp_probe.py. No device is opened; the transport is a fake."""
import contextlib
import io
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import cap_ramp_probe as probe  # noqa: E402
from grip_probe import Volatile, planned_frames  # noqa: E402
from flydigi import gpa6  # noqa: E402

MAPPING = bytes.fromhex('020200400600000000000000020040060000000000000001400140000000000002') + bytes(32)


class Fake:
    report_layout = gpa6.ReportLayout(0, 32)

    def __init__(self):
        self.writes = []

    def check_connected(self):
        pass

    def send(self, report, **kwargs):
        self.writes.append(report)
        return []


def columns(frame):
    """Per-sample (trigger, left, right) bytes of a waveform frame."""
    body = bytes(frame)[5:29]
    return [(body[3 * i], body[3 * i + 1], body[3 * i + 2]) for i in range(8)]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Limits(unittest.TestCase):
    def test_probe_ceiling_never_exceeds_the_runtime_cap_or_the_wire_ceiling(self):
        from safety_limits import SAMPLE_CAP
        self.assertEqual(probe.RUNTIME_CAP, SAMPLE_CAP)           # the doc constant must not drift
        from safety_limits import WIRE_CEILING
        self.assertLessEqual(probe.level_amplitude(probe.MAX_LEVEL), SAMPLE_CAP)
        self.assertLessEqual(probe.PROBE_AMPLITUDE_MAX, WIRE_CEILING)
        self.assertLessEqual(probe.level_amplitude(probe.MAX_LEVEL), probe.PROBE_AMPLITUDE_MAX)
        self.assertEqual(probe.MAX_LEVEL, 38)
        self.assertEqual(probe.PROBE_AMPLITUDE_MAX, 0.30)
        self.assertLessEqual(probe.level_amplitude(probe.MAX_LEVEL), 0.30)
        self.assertGreater(probe.level_amplitude(probe.MAX_LEVEL + 1), 0.30)   # 39 stays refused, and so does 40
        self.assertEqual(probe.CONFIRM_ABOVE_LEVEL, 25)
        self.assertLessEqual(max(probe.LADDER), probe.MAX_LEVEL)

    def test_level_bounds(self):
        for bad in (0, -1, 39, 40, 41, 63, 64, 100, 127, 2.5, True, None, '5'):
            with self.assertRaises(ValueError, msg=repr(bad)):
                probe.check_level(bad)
        for good in (1, 13, 25, 26, 38):
            self.assertEqual(probe.check_level(good), good)

    def test_seconds_bounds(self):
        for bad in (0, 0.5, 31, float('nan'), float('inf'), True, None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                probe.check_seconds(bad)
        for good in (1, 10, 30):
            self.assertEqual(probe.check_seconds(good), good)

    def test_planner_refuses_out_of_range_requests(self):
        with self.assertRaises(ValueError):
            probe.plan_level_frames(39, 'left')
        with self.assertRaises(ValueError):
            probe.plan_level_frames(5, 'left', seconds=31)
        with self.assertRaises(ValueError):
            probe.plan_level_frames(5, 'middle')


class Planner(unittest.TestCase):
    def test_encoded_peak_never_exceeds_level_and_reaches_it(self):
        for level in range(1, probe.MAX_LEVEL + 1):
            frames, info = probe.plan_level_frames(level, 'left', seconds=2)
            self.assertLessEqual(info['max_encoded_offset'], level)
            self.assertGreaterEqual(info['max_encoded_offset'], level - 1)

    def test_frame_counts_follow_seconds(self):
        for seconds, expected in ((1, 125), (10, 1250), (30, 3750)):
            frames, info = probe.plan_level_frames(3, 'left', seconds=seconds)
            self.assertEqual(len(frames), expected)
            self.assertEqual(info['frames'], expected)
            self.assertAlmostEqual(info['seconds'], seconds)

    def test_only_the_selected_grip_moves_and_trigger_stays_neutral(self):
        for side in ('left', 'right', 'both'):
            frames, _ = probe.plan_level_frames(20, side, seconds=2)
            moved = {'left': False, 'right': False}
            for frame in frames:
                for trigger, left, right in columns(frame):
                    self.assertEqual(trigger, 128)
                    moved['left'] |= left != 128
                    moved['right'] |= right != 128
            self.assertEqual(moved['left'], side in ('left', 'both'))
            self.assertEqual(moved['right'], side in ('right', 'both'))

    def test_fade_in_and_out_with_a_plateau_between(self):
        frames, _ = probe.plan_level_frames(20, 'left', seconds=2)
        offset = lambda frame: max(abs(l - 128) for _, l, _ in columns(frame))
        self.assertLessEqual(offset(frames[0]), 2)                 # starts near zero
        self.assertLessEqual(offset(frames[-1]), 2)                # ends near zero
        middle = frames[len(frames) // 2 - 3:len(frames) // 2 + 3]
        self.assertGreaterEqual(max(offset(f) for f in middle), 19)

    def test_signal_is_an_80_hz_sine(self):
        frames, info = probe.plan_level_frames(25, 'left', seconds=2)
        samples = [l - 128 for f in frames for _, l, _ in columns(f)]
        rising = sum(1 for a, b in zip(samples[500:1500], samples[501:1501]) if a < 0 <= b)
        self.assertIn(rising, (79, 80, 81))                        # about 80 cycles in 1 s
        self.assertEqual(info['frequency_hz'], 80)


class Transport(unittest.TestCase):
    def test_volatile_admits_only_the_planned_frames(self):
        setup, _, neutral, disable, restores = planned_frames(MAPPING, 'left')
        frames, _ = probe.plan_level_frames(13, 'left', seconds=1)
        stronger, _ = probe.plan_level_frames(38, 'left', seconds=1)     # a louder frame that was NOT planned
        fake = Fake()
        audit = Volatile(fake, setup + frames + [neutral] + disable + restores)
        wrap = fake.report_layout.wrap
        with self.assertRaises(ValueError):
            audit.send(wrap(frames[60]), wait=0)                         # not admitted yet
        audit.admitted = True
        with self.assertRaises(ValueError):
            audit.send(wrap(stronger[60]), wait=0)                       # louder than planned
        with self.assertRaises(ValueError):
            audit.send(wrap(frames[60]), wait=0.3)                       # waiting for a reply is not allowed
        audit.send(wrap(frames[60]), wait=0)
        self.assertEqual(len(fake.writes), 1)


class HighLevelGuards(unittest.TestCase):
    def test_up_to_the_first_ceiling_needs_no_confirmation(self):
        for level in (1, 13, 25):
            probe.check_high_level(level, 30, None)

    def test_above_it_needs_a_matching_confirmation(self):
        for level in (26, 33, 38):
            with self.assertRaises(ValueError, msg=str(level)):
                probe.check_high_level(level, 10, None)
            with self.assertRaises(ValueError, msg=str(level)):
                probe.check_high_level(level, 10, level - 1)      # a typo in either number is caught
            probe.check_high_level(level, 10, level)

    def test_above_it_one_step_is_limited_to_ten_seconds(self):
        probe.check_high_level(33, 10, 33)
        for seconds in (10.5, 11, 30):
            with self.assertRaises(ValueError):
                probe.check_high_level(33, seconds, 33)

    def test_the_ladder_stays_within_the_ceiling_with_small_steps_above_25(self):
        self.assertEqual(max(probe.LADDER), probe.MAX_LEVEL)
        above = [x for x in probe.LADDER if x >= probe.CONFIRM_ABOVE_LEVEL]
        self.assertLessEqual(max(b - a for a, b in zip(above, above[1:])), 6)

    def test_every_level_up_to_the_ceiling_plans_within_bounds(self):
        for level in (26, 33, 38):
            frames, info = probe.plan_level_frames(level, 'left', seconds=2)
            self.assertLessEqual(info['max_encoded_offset'], level)
            self.assertGreaterEqual(info['max_encoded_offset'], level - 1)


class Streaming(unittest.TestCase):
    def test_every_frame_is_sent_once_in_order(self):
        clock, sent, result = Clock(), [], {}
        frames = [bytes([i]) for i in range(40)]
        probe.stream_frames(sent.append, frames, lambda: False, result, clock=clock, sleep=clock.sleep)
        self.assertEqual(sent, frames)
        self.assertEqual(result['reports_sent'], 40)
        self.assertLess(result['max_host_lateness_ms'], 1e-6)
        self.assertAlmostEqual(result['elapsed_ms'], 40 * 8, places=3)

    def test_stop_request_ends_the_stream_early_without_error(self):
        clock, sent, result = Clock(), [], {}
        frames = [bytes([i]) for i in range(40)]
        probe.stream_frames(sent.append, frames, lambda: len(sent) >= 5, result, clock=clock, sleep=clock.sleep)
        self.assertEqual(len(sent), 5)

    def test_more_than_24_ms_late_aborts_instead_of_replaying_a_backlog(self):
        clock, sent, result = Clock(), [], {}

        def send(frame):
            sent.append(frame)
            if len(sent) == 3:
                clock.now += 0.2                                          # host stalls for 200 ms

        with self.assertRaises(RuntimeError):
            probe.stream_frames(send, [bytes([i]) for i in range(40)], lambda: False, result,
                                clock=clock, sleep=clock.sleep)
        self.assertEqual(len(sent), 3)                                    # nothing was sent late


class CommandLine(unittest.TestCase):
    def _baseline(self, tmp, **info_override):
        info = {'device_type': 153, 'features_raw': 0x9f, 'firmware': [0x9086, 0, 0, 0]}
        info.update(info_override)
        path = Path(tmp) / 'snapshot.json'
        path.write_text(json.dumps({'consistent': True, 'info': info, 'ram': {'6': {'hex': MAPPING.hex()}}}))
        return path

    def _run(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = probe.main(argv)
        return code, out.getvalue()

    def test_list_levels_needs_no_baseline_and_opens_nothing(self):
        with mock.patch.object(probe, 'open_verified_controller', side_effect=AssertionError('device opened')):
            code, text = self._run(['--list-levels'])
        self.assertEqual(code, 0)
        self.assertIn('probe ceiling', text)
        self.assertIn('the old runtime cap', text)

    def test_plan_only_does_not_open_the_device_or_write_evidence(self):
        evidence = probe.ROOT / 'evidence'
        before = set(os.listdir(evidence))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(probe, 'open_verified_controller', side_effect=AssertionError('device opened')):
            code, text = self._run(['--baseline', str(self._baseline(tmp)), '--level', '38', '--confirm-level', '38', '--seconds', '10'])
        self.assertEqual(code, 0)
        self.assertIn('Plan only', text)
        self.assertEqual(set(os.listdir(evidence)), before)

    def test_run_requires_the_rumble_off_assertion(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(probe, 'open_verified_controller', side_effect=AssertionError('device opened')):
            with self.assertRaises(SystemExit) as caught:
                self._run(['--baseline', str(self._baseline(tmp)), '--level', '5', '--run'])
        self.assertEqual(caught.exception.code, 2)

    def test_out_of_range_arguments_exit_before_any_device_access(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(probe, 'open_verified_controller', side_effect=AssertionError('device opened')):
            base = str(self._baseline(tmp))
            for argv in (['--baseline', base, '--level', '39'], ['--baseline', base, '--level', '0'],
                         ['--baseline', base, '--level', '5', '--seconds', '31'],
                         ['--baseline', base, '--level', '5', '--seconds', '0'], ['--level', '5'],
                         ['--baseline', base]):
                with self.assertRaises(SystemExit, msg=str(argv)) as caught:
                    self._run(argv + ['--run', '--moonlight-rumble-off'])
                self.assertEqual(caught.exception.code, 2, msg=str(argv))

    def test_high_level_needs_confirmation_and_short_steps_on_the_command_line(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(probe, 'open_verified_controller', side_effect=AssertionError('device opened')):
            base = str(self._baseline(tmp))
            run = ['--run', '--moonlight-rumble-off']
            for argv in (['--baseline', base, '--level', '33'],                                   # no confirmation
                         ['--baseline', base, '--level', '33', '--confirm-level', '3'],           # the typo it exists for
                         ['--baseline', base, '--level', '33', '--confirm-level', '33', '--seconds', '11'],
                         ['--baseline', base, '--level', '45', '--confirm-level', '45']):         # beyond the ceiling
                with self.assertRaises(SystemExit, msg=str(argv)) as caught:
                    self._run(argv + run)
                self.assertEqual(caught.exception.code, 2, msg=str(argv))
            code, text = self._run(['--baseline', base, '--level', '33', '--confirm-level', '33', '--seconds', '10'])
            self.assertEqual(code, 0)
            self.assertIn('level 33', text)

    def test_mock_bus_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'FLYDIGI_MOCK_BUS': '1'}):
            with self.assertRaises(SystemExit):
                self._run(['--baseline', str(self._baseline(tmp)), '--level', '5'])

    def test_unrecognised_device_baseline_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for override in ({'device_type': 99}, {'features_raw': 0}, {'firmware': [0x1234, 0, 0, 0]}):
                with self.assertRaises(SystemExit, msg=str(override)):
                    self._run(['--baseline', str(self._baseline(tmp, **override)), '--level', '5'])


class LaunchScript(unittest.TestCase):
    """Only paths that never reach the device: syntax and the no-argument refusal."""
    SCRIPT = str(Path(__file__).resolve().parents[1] / 'tools' / 'probe_level.sh')

    def test_script_has_valid_shell_syntax(self):
        import subprocess
        self.assertEqual(subprocess.run(['bash', '-n', self.SCRIPT]).returncode, 0)

    def test_script_without_a_level_refuses_before_running_anything(self):
        import subprocess
        result = subprocess.run(['bash', self.SCRIPT], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('usage', result.stderr)
        self.assertNotIn('probe:', result.stderr)                 # the run line is printed only after validation


if __name__ == '__main__':
    unittest.main()
