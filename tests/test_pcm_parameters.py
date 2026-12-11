# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from pcm_parameters import NUMERIC_OPTIONS, RUMBLE_TRIGGER_MULTIPLIER, TRIGGER_GAIN


class Parameters(unittest.TestCase):
    def test_public_schema_defaults_and_visible_boundaries_are_valid(self):
        import json
        for option in NUMERIC_OPTIONS.values():
            spec = json.loads(json.dumps(option.public_schema(), allow_nan=False))
            self.assertEqual(option.validate(spec['default']), spec['default'])
            self.assertEqual(option.validate(spec['ui_minimum']), spec['ui_minimum'])
            self.assertEqual(option.validate(spec['maximum']), spec['maximum'])
            self.assertGreater(spec['step'], 0)
    def test_defaults_and_boundaries(self):
        for option in NUMERIC_OPTIONS.values():
            with self.subTest(option=option.key):
                self.assertEqual(option.read({}), option.default)
                self.assertEqual(option.validate(option.maximum), option.maximum)
                if option.include_minimum:
                    self.assertEqual(option.validate(option.minimum), option.minimum)
                else:
                    with self.assertRaises(ValueError): option.validate(option.minimum)

    def test_invalid_values_raise_validation_errors(self):
        for option in NUMERIC_OPTIONS.values():
            for value in (True, False, None, '1', float('nan'), float('inf'), -float('inf'), 10**1000, -(10**1000)):
                with self.subTest(option=option.key, value=type(value).__name__), self.assertRaises(ValueError):
                    option.validate(value)

    def test_multiplier_zero_is_supported_but_trigger_gain_zero_is_not(self):
        self.assertEqual(RUMBLE_TRIGGER_MULTIPLIER.validate(0), 0)
        with self.assertRaises(ValueError): TRIGGER_GAIN.validate(0)
