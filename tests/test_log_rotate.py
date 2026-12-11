# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from log_rotate import LogRotator


class LogRotateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / 'supervisor.log'

    def tearDown(self):
        self.tmp.cleanup()

    def test_validation(self):
        with self.assertRaises(ValueError):
            LogRotator(self.path, max_bytes=0)
        with self.assertRaises(ValueError):
            LogRotator(self.path, backups=-1)
        LogRotator(self.path).close()

    def test_under_limit_single_file(self):
        with LogRotator(self.path, max_bytes=100, backups=2) as rotator:
            rotator.write(b'hello')
            rotator.write(b'world')
        self.assertEqual(self.path.read_bytes(), b'helloworld')
        self.assertFalse((self.dir / 'supervisor.log.1').exists())

    def test_rotation_moves_current_to_backup(self):
        with LogRotator(self.path, max_bytes=10, backups=2) as rotator:
            rotator.write(b'aaaa')  # 4
            rotator.write(b'bbbb')  # 8
            rotator.write(b'cccc')  # would be 12 -> rotate, then write
        self.assertEqual(self.path.read_bytes(), b'cccc')
        self.assertEqual((self.dir / 'supervisor.log.1').read_bytes(), b'aaaabbbb')

    def test_backups_shift_and_count_capped(self):
        with LogRotator(self.path, max_bytes=4, backups=2) as rotator:
            for chunk in (b'1111', b'2222', b'3333', b'4444'):
                rotator.write(chunk)
        self.assertEqual(self.path.read_bytes(), b'4444')
        self.assertEqual((self.dir / 'supervisor.log.1').read_bytes(), b'3333')
        self.assertEqual((self.dir / 'supervisor.log.2').read_bytes(), b'2222')
        self.assertFalse((self.dir / 'supervisor.log.3').exists())

    def test_all_chunks_reconstruct_in_order(self):
        chunks = [b'AAA', b'BBB', b'CCC', b'DDD', b'EEE']
        with LogRotator(self.path, max_bytes=6, backups=10) as rotator:
            for chunk in chunks:
                rotator.write(chunk)
        parts = [self.path] + [self.dir / f'supervisor.log.{i}' for i in range(1, 11)]
        joined = b''.join(p.read_bytes() for p in reversed(parts) if p.exists())
        self.assertEqual(joined, b''.join(chunks))


if __name__ == '__main__':
    unittest.main()
