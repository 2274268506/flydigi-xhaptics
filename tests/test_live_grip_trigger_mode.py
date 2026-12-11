#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline end-to-end checks of deliver_pcm trigger gating: linear default vs auto selectors.

No device, no playback. The pressure source is a scripted sequence of travel values.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import live_grip as lg  # noqa: E402
from pcm_grip_map import PcmFeed  # noqa: E402
from pressure_mix import pressure_gain  # noqa: E402
from trigger_mode import BINARY, LINEAR, TriggerModeSelector  # noqa: E402
from trigger_route import TriggerRouter  # noqa: E402


class FakeConsumer:
    def __init__(self, samples):
        self.feed = PcmFeed(0.1)
        self.feed.ready = list(samples)
        self.prefill_wait = 2.0

    def poll(self, timeout=0.0, now_ns=None):
        return 0


class ScriptedPressure:
    """Returns the scripted (left, right) travel per poll, then holds the last value."""
    def __init__(self, travels):
        self.travels = list(travels)
        self.i = 0

    def poll(self):
        v = self.travels[min(self.i, len(self.travels) - 1)]
        self.i += 1
        return v, v


def run(travels, selectors=None):
    """Drive deliver_pcm with one pressure poll per tick; stop when the script is used up."""
    consumer = FakeConsumer([(0.03, 0.03)] * 4000)
    pressure = ScriptedPressure(travels)
    result, frames = {'max_host_lateness_ms': 0.0}, []

    def stopped():
        # stopped() runs on every loop iteration, including busy waits between ticks,
        # so it must key off the pressure index, not a call count.
        return pressure.i >= len(travels)

    lg.deliver_pcm(consumer, 5, stopped, result, emit=frames.append,
                   pressure=pressure, trigger_enabled=True, trigger_gain=0.3,
                   trigger_mode='both', trigger_router=TriggerRouter(),
                   trigger_selectors=selectors)
    if result.get('stop_reason') != 'signal':
        raise AssertionError('script did not complete: stop_reason=%r' % result.get('stop_reason'))
    return result, frames


# One clean press cycle: rest, full press, release. Three of these make three clean presses.
CYCLE = [0] * 3 + [255] * 6 + [0] * 3


class LinearDefault(unittest.TestCase):
    def test_no_selectors_uses_linear_ramp(self):
        result, frames = run([0] * 3 + [200] * 40)
        self.assertTrue(frames)
        self.assertAlmostEqual(result['pressure']['left_gain'], pressure_gain(200), places=9)

    def test_no_selectors_release_has_no_tail(self):
        result, _ = run([255] * 10 + [0] * 40)
        self.assertEqual(result['pressure']['left_gain'], 0.0)


class AutoMode(unittest.TestCase):
    def test_clean_presses_switch_to_binary_and_keep_release_tail(self):
        left = TriggerModeSelector(binary_presses_required=3, debounce_ms=0.0, release_ms=1000.0)
        right = TriggerModeSelector(binary_presses_required=3, debounce_ms=0.0, release_ms=1000.0)
        travels = CYCLE * 3 + [0] * 20          # 20 ticks is about 160 ms, inside the 1000 ms tail
        result, frames = run(travels, selectors=(left, right))
        self.assertTrue(frames)
        self.assertEqual(left.mode, BINARY)
        self.assertEqual(right.mode, BINARY)
        # Linear would be 0 at travel 0; the binary tail is still decaying here.
        self.assertGreater(result['pressure']['left_gain'], 0.0)
        self.assertLess(result['pressure']['left_gain'], 1.0)

    def test_intermediate_value_switches_to_linear_and_matches_ramp(self):
        left = TriggerModeSelector(binary_presses_required=3, debounce_ms=0.0, release_ms=1000.0)
        right = TriggerModeSelector(binary_presses_required=3, debounce_ms=0.0, release_ms=1000.0)
        travels = [0, 100] + CYCLE * 2 + [200] * 40
        result, frames = run(travels, selectors=(left, right))
        self.assertTrue(frames)
        self.assertEqual(left.mode, LINEAR)
        self.assertAlmostEqual(result['pressure']['left_gain'], pressure_gain(200), places=9)

    def test_default_path_unchanged_when_selectors_absent(self):
        # Same script, no selectors: output gain must equal the linear ramp at every end point.
        result_a, _ = run([0] * 3 + [255] * 40)
        self.assertAlmostEqual(result_a['pressure']['left_gain'], pressure_gain(255), places=9)


class MotorMode(unittest.TestCase):
    def _motors(self, mode, release_ms=0.0, pulse_ms=0.0):
        from trigger_curve import TriggerCurve
        from trigger_motor import TriggerMotor
        curve = TriggerCurve([(10.0, 0.0), (50.0, 50.0), (80.0, 100.0)])
        return (TriggerMotor(curve, mode=mode, release_ms=release_ms, pulse_ms=pulse_ms),
                TriggerMotor(curve, mode=mode, release_ms=release_ms, pulse_ms=pulse_ms))

    def _run_motor(self, travels, motors):
        consumer = FakeConsumer([(0.03, 0.03)] * 4000)
        pressure = ScriptedPressure(travels)
        result, frames = {'max_host_lateness_ms': 0.0}, []

        def stopped():
            return pressure.i >= len(travels)

        lg.deliver_pcm(consumer, 5, stopped, result, emit=frames.append,
                       pressure=pressure, trigger_enabled=True, trigger_gain=0.3,
                       trigger_mode='both', trigger_router=TriggerRouter(),
                       trigger_motors=motors)
        self.assertEqual(result.get('stop_reason'), 'signal')
        return result

    def test_hold_motor_replaces_pressure_ramp(self):
        # 153 is 60% travel. The linear ramp (start 10%, full 20%) saturates at 1.0 here,
        # so the motor's curve value (below 100%) is distinguishable from the ramp.
        from trigger_curve import TriggerCurve
        curve = TriggerCurve([(10.0, 0.0), (50.0, 50.0), (80.0, 100.0)])
        expected = curve.strength_at(153 * 100.0 / 255.0) / 100.0
        result = self._run_motor([153] * 20, self._motors('hold'))
        self.assertAlmostEqual(result['pressure']['left_gain'], expected, places=9)
        self.assertNotAlmostEqual(result['pressure']['left_gain'], pressure_gain(153))

    def test_motor_silent_below_start_handle(self):
        # 20/255 is about 7.8%, below the curve's 10% start handle: strictly silent.
        result = self._run_motor([0] * 10 + [20] * 10, self._motors('hold'))
        self.assertEqual(result['pressure']['left_gain'], 0.0)

    def test_pulse_motor_fires_exactly_one_stroke_per_press(self):
        # Pulse is silent below the end handle (80% travel, about 204/255) and fires once when
        # travel reaches it. Record the left motor's output on every tick to check that.
        from trigger_curve import TriggerCurve
        from trigger_motor import TriggerMotor

        class Recording(TriggerMotor):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.outputs = []

            def step(self, now_ms, travel_pct):
                out = super().step(now_ms, travel_pct)
                self.outputs.append(out)
                return out

        curve = TriggerCurve([(10.0, 0.0), (50.0, 50.0), (80.0, 100.0)])
        left = Recording(curve, mode='pulse', release_ms=0.0, pulse_ms=0.0)
        right = Recording(curve, mode='pulse', release_ms=0.0, pulse_ms=0.0)
        travels = [0] * 5 + [100] * 5 + [255] * 5 + [0] * 5
        self._run_motor(travels, (left, right))
        # Ticks 5..9 are 100 (about 39%), below the end handle: silent.
        self.assertEqual(left.outputs[5:10], [0.0] * 5)
        # Ticks 10..14 are full press: exactly one non-zero stroke, then silence until rest.
        press = left.outputs[10:15]
        self.assertEqual(sum(1 for v in press if v > 0), 1)
        self.assertAlmostEqual(max(press), 1.0, places=9)

    def test_motors_and_selectors_are_mutually_exclusive(self):
        from trigger_mode import TriggerModeSelector
        sel = (TriggerModeSelector(), TriggerModeSelector())
        consumer = FakeConsumer([(0.03, 0.03)] * 40)
        with self.assertRaises(ValueError):
            lg.deliver_pcm(consumer, 1, lambda: True, {'max_host_lateness_ms': 0.0},
                           pressure=ScriptedPressure([0]), trigger_enabled=True,
                           trigger_router=TriggerRouter(), trigger_selectors=sel,
                           trigger_motors=self._motors('hold'))


if __name__ == '__main__':
    unittest.main()
