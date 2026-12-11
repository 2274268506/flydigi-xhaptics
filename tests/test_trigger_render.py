#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from safety_limits import SAMPLE_CAP  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import trigger_render as tr  # noqa: E402
from adaptive_trigger_map import map_trigger_event  # noqa: E402


class Render(unittest.TestCase):
    def test_plateau_scaled_to_cap_and_bounded(self):
        s = tr.level_plateau(1.0, 4)
        self.assertEqual(s, [SAMPLE_CAP] * 4)
        self.assertEqual(tr.level_plateau(0.5, 2, 0.03), [0.015, 0.015])
        for bad in (-0.1, 1.1, float('nan'), True):
            with self.assertRaises(ValueError):
                tr.level_plateau(bad, 1)
        with self.assertRaises(ValueError):
            tr.level_plateau(0.5, 1, SAMPLE_CAP * 1.1)

    def test_silent_when_released_and_plateau_when_pressed(self):
        ev = [{'t_ms': 0, 'level': 1.0}]
        press = [{'t_ms': 0, 'pressed': False}, {'t_ms': 3, 'pressed': True},
                 {'t_ms': 6, 'pressed': False}]
        out = tr.render_side(ev, press, 8)
        self.assertEqual(out, [0, 0, 0, SAMPLE_CAP, SAMPLE_CAP, SAMPLE_CAP, 0, 0])

    def test_event_change_updates_level(self):
        ev = [{'t_ms': 0, 'level': 0.5}, {'t_ms': 2, 'level': 1.0}]
        press = [{'t_ms': 0, 'pressed': True}]
        self.assertEqual(tr.render_side(ev, press, 4), [SAMPLE_CAP / 2, SAMPLE_CAP / 2, SAMPLE_CAP, SAMPLE_CAP])

    def test_none_level_is_silent_and_bad_level_refused(self):
        press = [{'t_ms': 0, 'pressed': True}]
        self.assertEqual(tr.render_side([{'t_ms': 0, 'level': None}], press, 2), [0.0, 0.0])
        with self.assertRaises(ValueError):
            tr.render_side([{'t_ms': 0, 'level': 2.0}], press, 2)

    def test_render_bounds_peak_and_sides_independent(self):
        left_ev = [{'t_ms': 0, 'level': 1.0}]
        right_ev = [{'t_ms': 0, 'level': 0.25}]
        lp = [{'t_ms': 0, 'pressed': True}]
        rp = [{'t_ms': 0, 'pressed': False}]
        r = tr.render(left_ev, right_ev, lp, rp, 3)
        self.assertEqual(r['rate_hz'], 1000)
        self.assertEqual(r['left'], [SAMPLE_CAP] * 3)
        self.assertEqual(r['right'], [0.0] * 3)
        self.assertLessEqual(r['peak'], SAMPLE_CAP)

    def test_single_pass_matches_naive_reference(self):
        def naive(events, press, duration, cap=SAMPLE_CAP):
            ev = sorted(events, key=lambda e: e['t_ms'])
            pr = sorted(press, key=lambda e: e['t_ms'])
            out = [0.0] * duration
            for t in range(duration):
                pressed = False
                for p in pr:
                    if p['t_ms'] <= t:
                        pressed = bool(p['pressed'])
                    else:
                        break
                if not pressed:
                    continue
                level = None
                for e in ev:
                    if e['t_ms'] <= t:
                        level = e['level']
                    else:
                        break
                if level is None:
                    continue
                out[t] = round(level * cap, 6)
            return out
        import random
        for trial in range(25):
            rnd = random.Random(trial)
            press = [{'t_ms': rnd.randrange(0, 300), 'pressed': rnd.random() < .5}
                     for _ in range(rnd.randrange(0, 15))]
            ev = [{'t_ms': rnd.randrange(0, 300), 'level': rnd.choice([None, rnd.random()])}
                  for _ in range(rnd.randrange(0, 15))]
            self.assertEqual(tr.render_side(ev, press, 300), naive(ev, press, 300), trial)

    def test_cap_refused_above_safety_ceiling(self):
        with self.assertRaises(ValueError):
            tr.render([], [], [], [], 1, trigger_cap=SAMPLE_CAP * 1.1)
        with self.assertRaises(ValueError):
            tr.render([], [], [], [], 1, trigger_cap=0)

    def test_preview_roundtrip_from_adaptive_map(self):
        # 0x06 vibration, amplitude 63/63 -> level 1.0 -> capped sample 0.06
        payload = bytes([80, 63, 0, 0, 0, 0, 0, 0, 0, 0]).hex()
        info = map_trigger_event(0x08 | 0x04, 0x06, payload, 0x00, '00' * 10,
                                 left_pressed=True, right_pressed=False)
        left_ev = tr.events_from_preview(info['left'])
        right_ev = tr.events_from_preview(info['right'])
        r = tr.render(left_ev, right_ev,
                      [{'t_ms': 0, 'pressed': True}], [{'t_ms': 0, 'pressed': True}], 2)
        self.assertEqual(r['left'], [SAMPLE_CAP, SAMPLE_CAP])
        self.assertEqual(r['right'], [0.0, 0.0])
        self.assertLessEqual(r['peak'], SAMPLE_CAP)

    def test_preview_invalid_or_malformed_is_silent(self):
        self.assertEqual(tr.events_from_preview({'trigger_sample': 0.}), [{'t_ms': 0, 'level': None}])
        self.assertEqual(tr.events_from_preview({'trigger_sample': 9.}), [{'t_ms': 0, 'level': None}])
        self.assertEqual(tr.events_from_preview(None), [])


if __name__ == '__main__':
    unittest.main()
