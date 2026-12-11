# SPDX-License-Identifier: GPL-3.0-or-later
import sys
from pathlib import Path
import unittest
import tempfile
import struct

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from readonly_snapshot import allowed
from grip_probe import (Volatile, planned_frames, identity_matches, motor_file_frames, cleanup_output,
                        read_ram_verified, read_ram_after, read_preflight_verified)
from flydigi import gpa6


class Fake:
    report_layout = gpa6.ReportLayout(0, 32)
    def __init__(self): self.writes = []; self.connected = True
    def check_connected(self):
        if not self.connected: raise OSError(19, 'No such device')
    def send(self, report, **kwargs): self.writes.append(report); return []


class Safety(unittest.TestCase):
    def test_preflight_retries_only_configuration_mismatch(self):
        info = {'device_type': 153, 'features_raw': 159, 'firmware': [1], 'connection_mode': 1}
        baseline = {'uid_before': 'unit', 'status_before': [0, 1], 'info': info}
        class Protocol:
            def __init__(self, states, uid='unit'):
                self.states = iter(states); self.calls = 0; self.current_uid = uid
            def info(self): return info
            def uid(self): return self.current_uid
            def config_state(self): self.calls += 1; return next(self.states)
        p = Protocol([[0, 2], [0, 1]])
        checks = read_preflight_verified(Fake(), p, baseline, attempts=2, delay=0)
        self.assertEqual(checks['configuration_current'], [0, 1])
        self.assertEqual(len(checks['configuration_observations']), 2)
        p = Protocol([[0, 2]])
        checks = read_preflight_verified(Fake(), p, baseline, attempts=2, delay=0, accept_checksum_change=True)
        self.assertEqual(checks['configuration_current'], [0, 2])
        self.assertEqual(p.calls, 1)
        p = Protocol([[0, 2], [0, 3]])
        self.assertNotEqual(read_preflight_verified(Fake(), p, baseline, attempts=2, delay=0)['configuration_current'], [0, 1])
        p = Protocol([[0, 2]], uid='other')
        self.assertFalse(read_preflight_verified(Fake(), p, baseline, attempts=2, delay=0)['uuid_matches'])
        self.assertEqual(p.calls, 1)
        disconnected = Fake(); disconnected.connected = False
        with self.assertRaises(OSError):
            read_preflight_verified(disconnected, Protocol([[0, 1]]), baseline, attempts=2, delay=0)
        self.assertEqual(disconnected.writes, [])

    def test_read_ram_verified_retries_transient_mismatch(self):
        mapping = bytes.fromhex('020200400600000000000000020040060000000000000001400140000000000002') + bytes(32)
        baseline = {'ram': {'6': {'hex': mapping.hex()}}}

        class Transient:
            def __init__(self):
                self.calls = 0

            def read_ram(self, key):
                self.calls += 1
                return mapping if self.calls >= 3 else bytes(len(mapping))

        before = read_ram_verified(Transient(), baseline, attempts=3, delay=0)
        self.assertEqual(before['6'], mapping)

        class Persistent:
            def read_ram(self, key):
                return bytes(len(mapping))

        with self.assertRaises(ValueError):
            read_ram_verified(Persistent(), baseline, attempts=2, delay=0)

    def test_read_ram_after_retries_structural_read_errors(self):
        mapping = bytes.fromhex('020200400600000000000000020040060000000000000001400140000000000002') + bytes(32)

        class Flaky:
            def __init__(self):
                self.calls = 0

            def read_ram(self, key):
                self.calls += 1
                if self.calls < 3:
                    raise gpa6.ProtocolError('RAM chunk status, ID, slot, length or index mismatch')
                return mapping

        self.assertEqual(read_ram_after(Flaky(), ['6'], attempts=3, delay=0)['6'], mapping)

        class Broken:
            def read_ram(self, key):
                raise gpa6.ProtocolError('persistent chunk mismatch')

        with self.assertRaises(gpa6.ProtocolError):
            read_ram_after(Broken(), ['6'], attempts=2, delay=0)

    def test_trigger_enable_frame_only_when_requested(self):
        mapping = bytes.fromhex('020200400600000000000000020040060000000000000001400140000000000002') + bytes(32)
        setup_off, *_ = planned_frames(mapping, 'both')
        setup_on, *_ = planned_frames(mapping, 'both', triggers=True)
        self.assertEqual(setup_off[0][4:7], bytes.fromhex('010200'))
        self.assertEqual(setup_on[0][4:9], bytes.fromhex('0102030040'))
        self.assertEqual(len(setup_on[0]), 32)
        setup_06, *_ = planned_frames(mapping, 'both', triggers=True, trigger_params='0640')
        self.assertEqual(setup_06[0][4:9], bytes.fromhex('0102030640'))
        with self.assertRaises(ValueError):
            planned_frames(mapping, 'both', triggers=True, trigger_params='0140')

    def test_connected_cleanup_neutral_disable_and_verified_replay(self):
        mapping = bytes.fromhex('020200400600000000000000020040060000000000000001400140000000000002') + bytes(32)
        setup, pulses, neutral, disable, restore = planned_frames(mapping, 'left')
        fake = Fake(); audit = Volatile(fake, setup + pulses + [neutral] + disable + restore)
        audit.admitted = True
        class Protocol:
            def uid(self): return 'same-unit'
            def config_state(self): return [0, 1]
            def read_ram(self, key):
                if key != 6: raise AssertionError('Unexpected RAM request')
                return mapping
        baseline = {'uid_before': 'same-unit', 'status_before': [0, 1]}
        result = {'cleanup_errors': []}
        cleanup_output(audit, fake, Protocol(), baseline, {'6': mapping}, neutral, disable, restore, result)
        self.assertEqual(len(fake.writes), 9)
        self.assertTrue(result['runtime_replay_writes_completed'])
        self.assertEqual(result['cleanup_errors'], [])
        fake.writes.clear()
        result = {'cleanup_errors': []}
        cleanup_output(audit, fake, Protocol(), dict(baseline, uid_before='other-unit'), {'6': mapping}, neutral, disable, restore, result)
        self.assertEqual(len(fake.writes), 5)  # no stale replay after UUID mismatch
        self.assertTrue(result['cleanup_errors'])
        self.assertNotIn('runtime_replay_writes_completed', result)

    def test_cleanup_allows_checksum_change_only_when_all_ram_matches(self):
        mapping = bytes.fromhex('020200400600000000000000020040060000000000000001400140000000000002') + bytes(32)
        setup, pulses, neutral, disable, restore = planned_frames(mapping, 'left')
        fake = Fake(); audit = Volatile(fake, setup + pulses + [neutral] + disable + restore)
        audit.admitted = True
        class Protocol:
            def __init__(self, changed=False): self.changed = changed
            def uid(self): return 'unit'
            def config_state(self): return [0, 99]
            def read_ram(self, key): return b'changed' if self.changed and key == 1 else (mapping if key == 6 else b'other')
        baseline = {'uid_before': 'unit', 'status_before': [0, 1]}
        before = {'1': b'other', '6': mapping}
        result = {'cleanup_errors': []}
        cleanup_output(audit, fake, Protocol(), baseline, before, neutral, disable, restore, result)
        self.assertTrue(result.get('runtime_replay_writes_completed'))
        fake.writes.clear(); result = {'cleanup_errors': []}
        cleanup_output(audit, fake, Protocol(True), baseline, before, neutral, disable, restore, result)
        self.assertTrue(result['cleanup_errors'])
        self.assertNotIn('runtime_replay_writes_completed', result)
        self.assertEqual(len(fake.writes), 5)
    def test_device_loss_refuses_write_and_stale_cleanup(self):
        mapping = bytes.fromhex('020200400600000000000000020040060000000000000001400140000000000002') + bytes(32)
        setup, pulses, neutral, disable, restore = planned_frames(mapping, 'left')
        fake = Fake(); audit = Volatile(fake, setup + pulses + [neutral] + disable + restore)
        audit.admitted = True
        fake.connected = False
        with self.assertRaises(OSError): audit.send(fake.report_layout.wrap(pulses[0]), wait=0)
        self.assertEqual(fake.writes, [])
        result = {'cleanup_errors': []}
        cleanup_output(audit, fake, None, {}, {}, neutral, disable, restore, result)
        self.assertIn('cleanup_unavailable_device_lost', result)
        self.assertEqual(fake.writes, [])
        self.assertNotIn('runtime_replay_writes_completed', result)
    def test_motor_file_validation_and_scaling(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / 'motor.f32le'
            p.write_bytes(struct.pack('<4f', 1, -1, 0.5, 0))
            frames, meta = motor_file_frames(p, 'both')
            self.assertEqual(len(frames), 1)
            self.assertEqual(meta['source_frames'], 2)
            self.assertEqual(meta['padding_frames'], 6)
            self.assertAlmostEqual(meta['output_peak'], 0.06)
            self.assertTrue(all(abs(b - 128) <= 8 for b in frames[0][5:29]))
            for raw in (b'bad', bytes(8), struct.pack('<2f', float('nan'), 0),
                        struct.pack('<2f', 1.1, 0), bytes(6501 * 8)):
                p.write_bytes(raw)
                with self.assertRaises(ValueError): motor_file_frames(p, 'both')
    def test_json_firmware_roundtrip(self):
        current = dict(device_type=153, features_raw=159, connection_mode=0, firmware=(0x9086, 0))
        baseline = dict(current, firmware=[0x9086, 0])
        self.assertTrue(identity_matches(current, baseline))
        self.assertFalse(identity_matches(current, dict(baseline, firmware=[0x9068, 0])))
    def test_readonly_refuses_output_and_persistent_writes(self):
        for cmd in (0x53, 0x57, 0xa0, 0xa4, 0xa7, 0x11):
            self.assertFalse(allowed(b'\0' + gpa6.frame(cmd)))
        self.assertFalse(allowed(b'\0' + gpa6.frame(0xa3, bytes([2, 6]))))

    def test_waveform_bounds_and_routing(self):
        mapping = bytes.fromhex('020200400600000000000000020040060000000000000001400140000000000002') + bytes(32)
        for side in ('left', 'right', 'both'):
            setup, pulses, neutral, disable, restore = planned_frames(mapping, side)
            self.assertEqual(len(pulses), 32)
            for frame in pulses:
                self.assertEqual(frame[4] & 4, 0)  # trigger waveform disabled
                triples = list(zip(*[iter(frame[5:29])] * 3))
                self.assertTrue(all(t == 128 for t, _, _ in triples))
                if side == 'left': self.assertTrue(all(r == 128 for _, _, r in triples))
                if side == 'right': self.assertTrue(all(l == 128 for _, l, _ in triples))
                self.assertTrue(all(abs(x - 128) <= 8 for x in frame[5:29]))
            fake = Fake(); transport = Volatile(fake, setup + pulses + [neutral] + disable + restore)
            report = fake.report_layout.wrap(pulses[0])
            with self.assertRaises(ValueError): transport.send(report, wait=0)
            self.assertEqual(fake.writes, [])
            transport.admitted = True
            with self.assertRaises(ValueError): transport.send(report, wait=0.3)
            with self.assertRaises(ValueError): transport.send(fake.report_layout.wrap(gpa6.frame(0xa4)), wait=0)
            transport.send(report, wait=0)
            self.assertEqual(len(fake.writes), 1)


if __name__ == '__main__': unittest.main()
