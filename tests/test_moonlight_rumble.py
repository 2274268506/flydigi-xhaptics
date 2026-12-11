# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
from pathlib import Path
import socket
import sys
import time
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from moonlight_rumble import MoonlightRumbleFeed
from safety_limits import SAMPLE_CAP

class Feed(unittest.TestCase):
    def test_credential_checked_event_mix_cap_stop_and_replay(self):
        rx,tx=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM)
        try:
            mixer=MoonlightRumbleFeed(rx,native_gain=1)
            now=time.monotonic_ns()
            event=dict(schema=1,event='moonlight_feedback',kind='grip',player=0,low=65535,high=65535,
                       duration_ms=100,sequence=1,pid=os.getpid(),monotonic_ns=now,physical_forwarded=False)
            raw=json.dumps(event).encode();tx.send(raw);mixer.poll(now)
            self.assertEqual(mixer.accepted,1)
            output=mixer.mix([(SAMPLE_CAP,SAMPLE_CAP)]*8,now/1e9)
            self.assertTrue(all(abs(v)<=SAMPLE_CAP for pair in output for v in pair))
            tx.send(raw);mixer.poll(now)
            self.assertEqual(mixer.rejected,1)
            self.assertEqual(mixer.stats()['reject_reasons'], {'rumble_replay': 1})
            self.assertEqual(mixer.mix([(0,0)]*8,now/1e9+1),[(0,0)]*8)
        finally:rx.close();tx.close()
