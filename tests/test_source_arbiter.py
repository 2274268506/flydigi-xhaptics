#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
from source_arbiter import ManualSource  # noqa: E402


class Manual(unittest.TestCase):
    def test_default_is_dsp_only(self):
        m = ManualSource()
        self.assertTrue(m.dsp_allowed())
        self.assertFalse(m.pcm_allowed())

    def test_pcm_selected_disables_dsp_and_back(self):
        m = ManualSource('dsp')
        m.set_source('pcm')
        self.assertFalse(m.dsp_allowed())
        self.assertTrue(m.pcm_allowed())
        m.set_source('dsp')
        self.assertTrue(m.dsp_allowed())
        self.assertFalse(m.pcm_allowed())

    def test_only_manual_set_changes_source(self):
        m = ManualSource('pcm')
        for _ in range(100):
            self.assertFalse(m.dsp_allowed())   # no automatic switching

    def test_unknown_source_refused_and_state_kept(self):
        m = ManualSource('pcm')
        for bad in ('both', 'auto', None, '', 'PCM'):
            with self.assertRaises(ValueError):
                m.set_source(bad)
        self.assertTrue(m.pcm_allowed())


if __name__ == '__main__':
    unittest.main()
