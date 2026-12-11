# SPDX-License-Identifier: GPL-3.0-or-later
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from moonlight_client import MoonlightClient
from session_errors import RuntimeConflict


class Launcher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        binary = self.root / 'build/moonlight-vrr-compile/app/moonlight'
        binary.parent.mkdir(parents=True); binary.write_bytes(b'fixture')
        self.manifest = self.root / 'evidence/moonlight-pcm-continuous-composite-20261210/build.json'
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text(json.dumps({'binary_sha256': hashlib.sha256(b'fixture').hexdigest()}))
        self.client = MoonlightClient(self.root)

    def test_invalid_build_never_launches(self):
        self.manifest.write_text('{"binary_sha256":"wrong"}')
        with patch('moonlight_client.subprocess.Popen') as launch:
            with self.assertRaises(RuntimeConflict):
                self.client.open('moonlight', self.root / 'logs')
            launch.assert_not_called()

    def test_matching_external_process_is_used_without_ownership(self):
        with patch('moonlight_client.find_moonlight_clients', return_value=[{'pid': 10, 'current_session': True}]), \
             patch('moonlight_client.subprocess.Popen') as launch:
            self.assertIn('当前会话', self.client.open('moonlight', self.root / 'logs')['message'])
            launch.assert_not_called()
            self.assertIsNone(self.client.process)

    def test_replaced_client_is_not_mistaken_for_current_version(self):
        with patch('moonlight_client.find_moonlight_clients', return_value=[{'pid': 10, 'current_session': False, 'needs_restart': True}]), \
             patch('moonlight_client.subprocess.Popen') as launch:
            with self.assertRaisesRegex(RuntimeConflict, '旧版'):
                self.client.open('moonlight', self.root / 'logs')
            launch.assert_not_called()

    def test_failed_launch_does_not_claim_running_client(self):
        with patch('moonlight_client.find_moonlight_clients', return_value=[]), \
             patch('moonlight_client.subprocess.Popen', side_effect=OSError('launch failed')):
            with self.assertRaises(OSError):
                self.client.open('moonlight', self.root / 'logs')
            self.assertIsNone(self.client.process)
            self.assertIsNone(self.client.command)
