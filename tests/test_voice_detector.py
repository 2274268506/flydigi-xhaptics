# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline source-selection/command checks; never starts PipeWire recording."""
import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import voice_detector
import live_grip

TARGET = {'serial': 7, 'app': 'Moonlight', 'node': 'Moonlight', 'object_id': 20, 'process_id': None}


class Selection(unittest.TestCase):
    def test_live_owner_refuses_two_voice_sources_before_stream_lookup(self):
        with patch.object(live_grip, 'select_stream') as lookup, \
             patch.object(sys, 'argv', ['live_grip', '--serial', '7', '--preset', __file__,
                                       '--voice-vad', '--voice-gate-fd', '0']), \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error: live_grip.main()
            self.assertEqual(error.exception.code, 2)
            lookup.assert_not_called()

    def test_only_existing_canonical_playback_serial_is_accepted(self):
        with patch.object(voice_detector, 'playback_nodes', return_value=[TARGET]):
            self.assertEqual(voice_detector.resolve_target('Moonlight'), TARGET)
            self.assertEqual(voice_detector.resolve_target('unused-app', 7), TARGET)
            for serial in (None, 8, 0, -1, True):
                with self.assertRaises(ValueError): voice_detector.resolve_target('NotMoonlight', serial)
        for nodes in ([], [TARGET, TARGET]):
            with patch.object(voice_detector, 'playback_nodes', return_value=nodes):
                with self.assertRaises(ValueError): voice_detector.resolve_target('Moonlight', 7)

    def test_recording_has_strict_target_and_no_fallback_properties(self):
        command = voice_detector.capture_command(7, 48000)
        self.assertEqual(command[command.index('--target') + 1], '7')
        self.assertEqual(command[command.index('--channel-map') + 1], 'MONO')
        self.assertEqual(command[command.index('--latency') + 1], '256')
        props = command[command.index('-P') + 1]
        for prop in ('node.dont-fallback = true', 'node.dont-reconnect = true', 'stream.capture.sink = true'):
            self.assertIn(prop, props)

    def test_absent_stream_refuses_before_recording_process(self):
        with patch.object(voice_detector, 'playback_nodes', return_value=[]), \
             patch.object(voice_detector.subprocess, 'Popen') as spawn, \
             patch.object(sys, 'argv', ['voice_detector', '--serial', '7']), \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error: voice_detector.main()
            self.assertEqual(error.exception.code, 2)
            spawn.assert_not_called()

    def test_target_changed_during_launch_does_not_start_recorder(self):
        other = dict(TARGET, node='different-stream')
        with patch.object(voice_detector, 'resolve_target', side_effect=[TARGET, other]), \
             patch.object(voice_detector.subprocess, 'Popen') as spawn, \
             patch.object(sys, 'argv', ['voice_detector', '--serial', '7']), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(voice_detector.main(), 1)
            spawn.assert_not_called()


if __name__ == '__main__': unittest.main()
