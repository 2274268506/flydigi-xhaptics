#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Identity selection by physical device. Offline: synthetic observations only, no device opened."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import controller_selection as cs  # noqa: E402

UUID = '1420c56eaa1e00000000397b03000000'
INFO = {'model': 153}


def obs(path, physical, uuid=UUID):
    return {'path': path, 'physical': physical, 'uuid': uuid, 'info': dict(INFO)}


class ChooseIdentity(unittest.TestCase):
    def setUp(self):
        self.baseline = {'uid_before': UUID, 'info': dict(INFO)}
        # Make identity_matches succeed without calling real hardware helpers.
        self._orig = cs.identity_matches
        cs.identity_matches = lambda a, b: True

    def tearDown(self):
        cs.identity_matches = self._orig

    def test_interfaces_of_one_physical_device_count_once(self):
        observations = [obs('/dev/hidraw7', '3-5'), obs('/dev/hidraw8', '3-5'), obs('/dev/hidraw9', '3-5')]
        self.assertEqual(cs.choose_identity(observations, self.baseline), '/dev/hidraw7')

    def test_duplicate_observation_of_same_path_is_refused(self):
        observation = obs('/dev/hidraw7', '3-5')
        with self.assertRaisesRegex(ValueError, 'duplicate interface observations'):
            cs.choose_identity([observation, dict(observation)], self.baseline)

    def test_two_different_physical_devices_are_still_refused(self):
        observations = [obs('/dev/hidraw7', '3-5'), obs('/dev/hidraw10', '3-6')]
        with self.assertRaises(ValueError):
            cs.choose_identity(observations, self.baseline)

    def test_no_matching_uuid_is_refused(self):
        observations = [obs('/dev/hidraw7', '3-5', uuid='00' * 16)]
        with self.assertRaises(ValueError):
            cs.choose_identity(observations, self.baseline)

    def test_missing_physical_falls_back_to_path_identity(self):
        observations = [{'path': '/dev/hidraw7', 'uuid': UUID, 'info': dict(INFO)}]
        self.assertEqual(cs.choose_identity(observations, self.baseline), '/dev/hidraw7')


if __name__ == '__main__':
    unittest.main()
