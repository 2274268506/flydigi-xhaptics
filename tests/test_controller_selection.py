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


class IdentityReady(unittest.TestCase):
    def test_transient_timeout_retries_only_queries(self):
        from unittest.mock import Mock, patch
        protocol = Mock()
        protocol.info.side_effect = [cs.gpa6.ReplyTimeout('no reply'), INFO]
        protocol.uid.return_value = UUID
        with patch.object(cs.time, 'sleep') as pause:
            self.assertEqual(cs.read_identity_ready(protocol), (INFO, UUID))
        self.assertEqual(protocol.info.call_count, 2)
        protocol.uid.assert_called_once()
        pause.assert_called_once_with(.2)

    def test_persistent_timeout_is_bounded(self):
        from unittest.mock import Mock, patch
        protocol = Mock()
        protocol.info.side_effect = cs.gpa6.ReplyTimeout('no reply')
        with patch.object(cs.time, 'sleep'), self.assertRaises(cs.gpa6.ReplyTimeout):
            cs.read_identity_ready(protocol)
        self.assertEqual(protocol.info.call_count, 3)
        protocol.uid.assert_not_called()

    def test_other_errors_never_retry(self):
        from unittest.mock import Mock, patch
        for error in (ValueError('identity invalid'), OSError('device lost')):
            protocol = Mock()
            protocol.info.side_effect = error
            with patch.object(cs.time, 'sleep') as pause, self.assertRaises(type(error)):
                cs.read_identity_ready(protocol)
            self.assertEqual(protocol.info.call_count, 1)
            pause.assert_not_called()


class PreflightReady(unittest.TestCase):
    def test_preflight_retries_identity_without_bypassing_comparison(self):
        from unittest.mock import Mock, patch
        from grip_probe import read_preflight_verified
        info = {'device_type':153, 'features_raw':159, 'firmware':[1], 'connection_mode':1}
        baseline = {'uid_before':UUID, 'info':info, 'status_before':[0, 1]}
        protocol = Mock()
        protocol.info.side_effect = [cs.gpa6.ReplyTimeout('no reply'), info]
        protocol.uid.return_value = UUID
        protocol.config_state.return_value = [0, 1]
        ctrl = Mock()
        with patch.object(cs.time, 'sleep'):
            checks = read_preflight_verified(ctrl, protocol, baseline)
        self.assertTrue(checks['uuid_matches'])
        self.assertTrue(all(item['matches'] for item in checks['identity'].values()))
        self.assertEqual(protocol.info.call_count, 2)
        ctrl.send.assert_not_called()

    def test_preflight_identity_change_is_not_retried(self):
        from unittest.mock import Mock, patch
        from grip_probe import read_preflight_verified
        info = {'device_type':153, 'features_raw':159, 'firmware':[1], 'connection_mode':1}
        protocol = Mock()
        protocol.info.return_value = info
        protocol.uid.return_value = 'other'
        protocol.config_state.return_value = [0, 1]
        with patch.object(cs.time, 'sleep') as pause:
            checks = read_preflight_verified(Mock(), protocol, {'uid_before':UUID, 'info':info, 'status_before':[0,1]})
        self.assertFalse(checks['uuid_matches'])
        protocol.info.assert_called_once()
        pause.assert_not_called()
