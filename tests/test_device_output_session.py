# SPDX-License-Identifier: GPL-3.0-or-later
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from contextlib import ExitStack

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import device_output_session as module


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.ctrl, self.audit, self.protocol = Mock(), Mock(admitted=False), Mock()
        self.ctrl.report_layout.wrap.side_effect = lambda frame: frame
        self.info = {'device_type': 153, 'features_raw': 159, 'firmware': [0x9086], 'connection_mode': 1}
        self.baseline = {'uid_before': 'unit', 'info': self.info, 'status_before': [0, 1], 'ram': {'6': {'hex': '00'}}}
        self.checks = {'uuid_matches': True, 'configuration_current': [0, 2], 'identity': {'model': {'matches': True}}}
        self.protocol.read_ram.return_value = b'\0'
        self.protocol.uid.return_value = 'unit'
        self.protocol.info.return_value = self.info
        self.protocol.config_state.return_value = [0, 2]
        self.result = {'cleanup_errors': []}
        self.session = module.DeviceOutputSession(self.ctrl, self.audit, self.protocol, self.baseline,
                                                  ([b'setup'], b'neutral', [b'disable'], [b'restore']), self.result)
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(module, 'read_preflight_verified', return_value=self.checks))
        self.stack.enter_context(patch.object(module, 'read_ram_verified', return_value={'6': b'\0'}))
        self.after = self.stack.enter_context(patch.object(module, 'read_ram_after', return_value={'6': b'\0'}))
        self.cleanup = self.stack.enter_context(patch.object(module, 'cleanup_output'))

    def test_normal_exit_cleans_once_and_revokes_admission(self):
        self.session.verify()
        with self.session.output():
            self.session.send(b'wave')
            self.assertTrue(self.audit.admitted)
        self.cleanup.assert_called_once()
        self.assertEqual(self.session.phase, 'closed')
        self.assertFalse(self.audit.admitted)
        self.assertTrue(self.result['ram_unchanged'])
        with self.assertRaises(ValueError): self.session.send(b'wave')
        with self.assertRaises(ValueError):
            with self.session.output(): pass
        with self.assertRaises(ValueError): self.session.verify()

    def test_final_identity_timeout_recovers_before_any_output(self):
        from flydigi.gpa6 import ReplyTimeout
        self.protocol.info.side_effect = [ReplyTimeout('no reply'), self.info]
        with patch('controller_selection.time.sleep'):
            self.session.verify()
        self.assertEqual(self.session.phase, 'verified')
        self.audit.send.assert_not_called()
        self.assertFalse(self.audit.admitted)

    def test_final_identity_change_after_timeout_still_refuses(self):
        from flydigi.gpa6 import ReplyTimeout
        self.protocol.info.side_effect = [ReplyTimeout('no reply'), self.info]
        self.protocol.uid.return_value = 'another-device'
        with patch('controller_selection.time.sleep'), self.assertRaises(module.SessionError):
            self.session.verify()
        self.assertEqual(self.session.phase, 'failed')
        self.audit.send.assert_not_called()
        self.assertFalse(self.audit.admitted)

    def test_identity_failure_never_admits_or_writes(self):
        self.checks['uuid_matches'] = False
        with self.assertRaises(module.SessionError) as raised: self.session.verify()
        self.assertEqual(raised.exception.code, 'device_identity_changed')
        self.assertEqual(raised.exception.result_fields()['error_details']['fields'], ['UUID'])
        self.audit.send.assert_not_called()
        self.cleanup.assert_not_called()
        self.assertEqual(self.session.phase, 'failed')

    def test_partial_initialization_failure_cleans_and_preserves_error(self):
        self.session.verify()
        self.audit.send.side_effect = OSError('write failed')
        with self.assertRaisesRegex(OSError, 'write failed'):
            with self.session.output(): self.fail('output must not begin')
        self.cleanup.assert_called_once()
        self.after.assert_not_called()
        self.assertFalse(self.audit.admitted)

    def test_output_exception_cleans_and_revokes(self):
        self.session.verify()
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            with self.session.output(): raise RuntimeError('interrupted')
        self.cleanup.assert_called_once()
        self.assertEqual(self.session.phase, 'closed')
        self.assertFalse(self.audit.admitted)

    def test_device_changes_during_ram_read_never_write(self):
        self.protocol.uid.return_value = 'other-unit'
        with self.assertRaisesRegex(ValueError, 'during RAM check'):
            self.session.verify()
        self.audit.send.assert_not_called()
        self.cleanup.assert_not_called()

    def test_slot_change_is_observed_without_blocking(self):
        self.checks['configuration_current'] = [1, 2]
        self.session.verify()
        self.assertEqual(self.session.phase, 'verified')
        self.assertTrue(self.result['configuration_checks_ignored'])
        self.assertEqual(self.session.baseline['status_before'], [1, 2])
        self.assertTrue(self.checks['configuration_checksum_mismatch'])
        self.audit.send.assert_not_called()

    def test_slot_only_change_does_not_report_checksum_difference(self):
        self.checks['configuration_current'] = [1, 1]
        self.session.verify()
        self.assertFalse(self.checks['configuration_checksum_mismatch'])

    def test_cleanup_exception_still_revokes_output_permission(self):
        self.session.verify()
        self.cleanup.side_effect = OSError('cleanup failed')
        with self.assertRaisesRegex(OSError, 'cleanup failed'):
            with self.session.output(): pass
        self.cleanup.assert_called_once()
        self.assertFalse(self.audit.admitted)
        self.assertEqual(self.session.phase, 'closed')
