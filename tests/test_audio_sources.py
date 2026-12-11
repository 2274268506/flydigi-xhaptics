# SPDX-License-Identifier: GPL-3.0-or-later
"""No capture, desktop mutation, or HID access; synthetic metadata only.

Moonlight-private product: only selected application playback streams. Global
output-device (Audio/Sink) mixing was removed and must be rejected.
"""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from audio_sources import parse_nodes, resolve_source, validation_nodes, AudioSourceUnavailable
from safety_limits import SAMPLE_CAP  # noqa: E402
from start_moonlight import build_command
import live_grip
import voice_detector


def obj(serial, media_class, app='Player', node='player'):
    return {'type': 'PipeWire:Interface:Node', 'id': serial + 10, 'info': {'props': {
        'object.serial': serial, 'media.class': media_class, 'application.name': app,
        'node.name': node, 'node.description': 'Speakers'}}}


class Sources(unittest.TestCase):
    def setUp(self):
        # Sinks and microphones must be excluded; only playback streams remain.
        self.nodes = parse_nodes([obj(1, 'Stream/Output/Audio', app='Other'), obj(2, 'Stream/Output/Audio'),
                                  obj(3, 'Audio/Sink', node='speakers'),
                                  obj(4, 'Audio/Source', node='microphone')])

    def profile(self):
        return {'schema': 1, 'kind': 'experimental-audio-only-grip-profile', 'sample_cap': SAMPLE_CAP,
                'native_rumble_mix': False, 'voice_suppression': False, 'gain': .3, 'name': 'fixture',
                'default_seconds': 10, 'preset': __file__, 'auto_gain': __file__, 'baseline': __file__,
                'playback_application_name': 'Player', 'audio_source_mode': 'application',
                'audio_target_serial': 2, 'audio_node_name': 'player'}

    def test_sinks_and_microphones_excluded(self):
        self.assertEqual([n['serial'] for n in self.nodes], [1, 2])

    def test_select_by_app_name_and_fail_on_missing_or_ambiguous(self):
        self.assertEqual(resolve_source(self.profile(), self.nodes)['serial'], 2)
        # Serial is not a selector: a wrong or stale pinned serial still resolves by app name.
        for serial in (0, 999):
            self.assertEqual(resolve_source(dict(self.profile(), audio_target_serial=serial),
                                            self.nodes)['serial'], 2)
        with self.assertRaises(AudioSourceUnavailable):
            resolve_source(dict(self.profile(), playback_application_name='Missing'), self.nodes)
        with self.assertRaises(AudioSourceUnavailable):
            resolve_source(self.profile(), parse_nodes([obj(2, 'Stream/Output/Audio'),
                                                        obj(5, 'Stream/Output/Audio')]))

    def test_stale_serial_follows_single_app_stream(self):
        # Serial 2 is gone after a Moonlight restart; the one remaining stream is 9.
        nodes = parse_nodes([obj(9, 'Stream/Output/Audio', app='Player'),
                             obj(3, 'Audio/Sink', node='speakers')])
        chosen = resolve_source(dict(self.profile(), audio_target_serial=2), nodes)
        self.assertEqual(chosen['serial'], 9)

    def test_stale_serial_with_two_app_streams_still_fails_closed(self):
        nodes = parse_nodes([obj(8, 'Stream/Output/Audio', app='Player'),
                             obj(9, 'Stream/Output/Audio', app='Player')])
        with self.assertRaises(AudioSourceUnavailable):
            resolve_source(dict(self.profile(), audio_target_serial=2), nodes)

    def test_two_streams_of_same_app_fail_closed_even_with_matching_serial(self):
        nodes = parse_nodes([obj(2, 'Stream/Output/Audio', app='Player'),
                             obj(9, 'Stream/Output/Audio', app='Player')])
        with self.assertRaises(AudioSourceUnavailable):
            resolve_source(self.profile(), nodes)

    def test_system_mode_is_rejected(self):
        for profile in (dict(self.profile(), audio_source_mode='system'),
                        dict(self.profile(), audio_source_mode='global')):
            with self.assertRaises(ValueError):
                resolve_source(profile, self.nodes)
            with self.assertRaises(ValueError):
                build_command(profile, self.nodes)

    def test_command_modes_are_capture_only_by_default(self):
        command = build_command(self.profile(), self.nodes)
        self.assertEqual(command[command.index('--serial') + 1], '2')
        self.assertNotIn('--audio-source-mode', command)
        self.assertNotIn('--run', command)
        self.assertEqual(validation_nodes(self.profile())[0]['media_class'], 'Stream/Output/Audio')

    def test_runtime_and_vad_reject_non_application(self):
        with patch.object(live_grip, 'playback_nodes', return_value=self.nodes):
            self.assertEqual(live_grip.select_stream(2, app_name='Player')['serial'], 2)
            with self.assertRaises(ValueError):
                live_grip.select_stream(2)
        with patch.object(voice_detector, 'playback_nodes', return_value=self.nodes):
            self.assertEqual(voice_detector.resolve_target('unused', 2)['serial'], 2)
            with self.assertRaises(ValueError):
                voice_detector.resolve_target('unused', 2, 'system')

    def test_select_stream_stale_serial_follows_single_app_stream(self):
        nodes = parse_nodes([obj(48153, 'Stream/Output/Audio', app='Moonlight')])
        with patch.object(live_grip, 'playback_nodes', return_value=nodes):
            self.assertEqual(live_grip.select_stream(47878, app_name='Moonlight')['serial'], 48153)

    def test_select_stream_stale_serial_with_two_app_streams_fails_closed(self):
        nodes = parse_nodes([obj(48043, 'Stream/Output/Audio', app='Moonlight'),
                             obj(48044, 'Stream/Output/Audio', app='Moonlight')])
        with patch.object(live_grip, 'playback_nodes', return_value=nodes):
            with self.assertRaises(ValueError):
                live_grip.select_stream(47878, app_name='Moonlight')

    def test_select_stream_application_mode_requires_app_name(self):
        nodes = parse_nodes([obj(48153, 'Stream/Output/Audio', app='Moonlight')])
        with patch.object(live_grip, 'playback_nodes', return_value=nodes):
            with self.assertRaises(ValueError):
                live_grip.select_stream(47878)

    def test_invalid_fields_refused(self):
        for updates in ({'audio_source_mode': 'microphone'}, {'audio_target_serial': True},
                        {'audio_target_serial': -1}, {'audio_node_name': 'bad\nnode'}):
            with self.assertRaises(ValueError):
                resolve_source(dict(self.profile(), **updates), self.nodes)

if __name__ == '__main__':
    unittest.main()
