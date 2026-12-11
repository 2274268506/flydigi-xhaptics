#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import sync_moonlight_exporter as sync  # noqa: E402


class SyncExporter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.src = base / 'src' / 'MoonlightFeedbackExport.h'
        self.src.parent.mkdir(parents=True)
        self.src.write_text('// v2\n', encoding='utf-8')
        self.root = base / 'tree'
        inp = self.root / 'app/streaming/input'
        (inp / 'steamcontroller').mkdir(parents=True)
        (inp / 'MoonlightFeedbackExport.h').write_text('// v1\n', encoding='utf-8')
        for rel in ('gamepad.cpp', 'steamcontroller/steamcontrollerhost.cpp', 'unrelated.cpp'):
            body = '#include "MoonlightFeedbackExport.h"\n' if rel != 'unrelated.cpp' else '#include <vector>\n'
            (inp / rel).write_text(body, encoding='utf-8')
        self.old = time.time() - 3600
        for rel in ('gamepad.cpp', 'steamcontroller/steamcontrollerhost.cpp', 'unrelated.cpp'):
            os.utime(inp / rel, (self.old, self.old))

    def tearDown(self):
        self.tmp.cleanup()

    def test_dry_run_reports_without_changing_files(self):
        report = sync.plan(self.src, self.root)
        self.assertTrue(report['needs_copy'])
        self.assertEqual(len(report['includers']), 2)
        self.assertEqual((self.root / 'app/streaming/input/MoonlightFeedbackExport.h').read_text(), '// v1\n')

    def test_apply_copies_header_and_touches_only_includers(self):
        sync.apply(self.src, self.root)
        inp = self.root / 'app/streaming/input'
        self.assertEqual((inp / 'MoonlightFeedbackExport.h').read_text(), '// v2\n')
        self.assertGreater((inp / 'gamepad.cpp').stat().st_mtime, self.old)
        self.assertGreater((inp / 'steamcontroller/steamcontrollerhost.cpp').stat().st_mtime, self.old)
        self.assertAlmostEqual((inp / 'unrelated.cpp').stat().st_mtime, self.old, places=3)

    def test_up_to_date_tree_needs_no_copy(self):
        sync.apply(self.src, self.root)
        self.assertFalse(sync.plan(self.src, self.root)['needs_copy'])


if __name__ == '__main__':
    unittest.main()
