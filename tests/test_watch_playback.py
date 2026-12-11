#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import watch_playback as wp  # noqa: E402


def node(obj_id, serial, app='Moonlight'):
    return {'id': obj_id, 'type': 'PipeWire:Interface:Node', 'info': {'props': {'media.class': 'Stream/Output/Audio',
                                             'object.serial': serial,
                                             'application.name': app,
                                             'node.name': app}}}


class CheckTarget(unittest.TestCase):
    def setUp(self):
        self.target = {'object_id': 304, 'serial': 48153, 'app': 'Moonlight',
                       'node': 'Moonlight', 'process_id': None}

    def test_present_identical_node_passes(self):
        wp.check_target(self.target, [node(304, 48153)])

    def test_absent_node_raises(self):
        with self.assertRaises(ValueError):
            wp.check_target(self.target, [node(300, 1)])

    def test_changed_identity_raises(self):
        with self.assertRaises(ValueError):
            wp.check_target(self.target, [node(305, 48153)])

    def test_unrelated_sink_objects_do_not_break_check(self):
        dump = [{'id': 9, 'type': 'PipeWire:Interface:Node', 'info': {'props': {'media.class': 'Audio/Sink', 'object.serial': 7}}},
                node(304, 48153)]
        wp.check_target(self.target, dump)


if __name__ == '__main__':
    unittest.main()
