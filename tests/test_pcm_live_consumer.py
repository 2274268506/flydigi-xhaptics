#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import math
import os
import socket
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import pcm_live_consumer as plc  # noqa: E402
from haptic_pcm_record import HEADER  # noqa: E402
from pcm_grip_map import PcmStream  # noqa: E402

NOW = 5_000_000_000


def packet(frames=240, sequence=0, stamp=NOW, slot=0, magic=b'XHPC', pid=None, amp=12000):
    pid = os.getpid() if pid is None else pid
    payload = b''.join(struct.pack('<hh', int(amp * math.sin(i * .05)), int(amp * math.sin(i * .03)))
                       for i in range(frames))
    return HEADER.pack(magic, 1, slot, frames, pid, sequence, 1, stamp) + payload


class Live(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.path = os.path.join(self.tmp.name, 'pcm.sock')
        self.consumer = plc.PcmLiveConsumer(self.path, 0, 0.2)
        self.tx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)

    def tearDown(self):
        self.tx.close()
        self.consumer.close()
        self.tmp.cleanup()

    def send(self, raw, now_ns=None):
        self.tx.sendto(raw, self.path)
        stamp = HEADER.unpack_from(raw)[7] if len(raw) >= HEADER.size else NOW
        return self.consumer.poll(timeout=1.0, now_ns=now_ns if now_ns is not None else stamp + 1000)

    def test_rumble_mapping_attack_curve_and_reset(self):
        from rumble_mapping import RumbleMapping
        mapping=RumbleMapping()
        block=mapping.block(65535,0)
        self.assertGreater(block[0][0],0)
        self.assertLess(block[0][0],1)
        self.assertEqual(block[-1],(1.0,0.0))
        mapping.reset()
        self.assertEqual(mapping.block(0,0)[-1],(0.0,0.0))
        curved=RumbleMapping(points=((0,0),(50,25),(100,100)),attack_ms=0)
        self.assertLess(curved.block(32767,0)[0][0],.3)

    def test_admission_reset_discards_old_input_and_accepts_new_input(self):
        self.consumer.feed.ready.extend([(0.2, 0.2)] * 24)
        self.tx.sendto(packet(), self.path)
        summary = self.consumer.discard_pending(limit=4)
        self.assertEqual(summary['datagrams'], 1)
        self.assertEqual(summary['mapped_pairs'], 24)
        self.assertFalse(summary['limit_reached'])
        self.assertEqual(self.consumer.feed.ready, [])
        self.assertEqual(self.consumer.stats['accepted'], 0)
        self.send(packet(sequence=2))
        self.assertEqual(self.consumer.stats['accepted'], 1)
        with self.assertRaises(ValueError):
            self.consumer.discard_pending(limit=0)

    def test_native_rumble_fallback_expires_and_zero_pcm_takes_priority(self):
        import json
        path=os.path.join(self.tmp.name,'rumble.sock')
        consumer=plc.PcmLiveConsumer(path,0,.2,direct=True)
        try:
            event=dict(schema=1,event='moonlight_feedback',kind='grip',player=0,low=65535,high=30000,
                       duration_ms=100,monotonic_ns=NOW,sequence=1,pid=os.getpid(),physical_forwarded=False)
            consumer._handle(json.dumps(event).encode(),NOW,os.getpid())
            consumer._fill_rumble(NOW)
            self.assertEqual(consumer.stats['rumble_fallback_blocks'],1)
            consumer._fill_rumble(NOW+200_000_000)
            self.assertEqual(consumer.stats['rumble_fallback_blocks'],1)
            self.assertEqual(consumer.feed.ready,[])
            consumer._handle(packet(amp=0),NOW+1000,os.getpid())
            consumer._fill_rumble(NOW+20_000_000)
            self.assertTrue(consumer.pcm_seen)
            self.assertEqual(consumer.stats['rumble_fallback_blocks'],1)
        finally:consumer.close()

    def test_rumble_rejection_reasons_are_distinguishable(self):
        import json
        path=os.path.join(self.tmp.name,'reasons.sock')
        consumer=plc.PcmLiveConsumer(path,0,.2,direct=True)
        try:
            event=dict(schema=1,event='moonlight_feedback',kind='grip',player=0,low=100,high=0,
                       duration_ms=100,monotonic_ns=NOW,sequence=1,pid=os.getpid(),physical_forwarded=False)
            raw=json.dumps(event).encode()
            consumer._handle(raw,NOW+300_000_000,os.getpid())
            consumer._handle(raw,NOW,os.getpid())
            consumer._handle(raw,NOW,os.getpid())
            self.assertEqual(consumer.stats['reject_reasons']['rumble_stale_or_future'],1)
            self.assertEqual(consumer.stats['reject_reasons']['rumble_replay'],1)
        finally: consumer.close()

    def test_pcm_gap_allows_fresh_rumble_and_pcm_resumes_without_old_queue(self):
        import json
        path = os.path.join(self.tmp.name, 'switch.sock')
        consumer = plc.PcmLiveConsumer(path, 0, .2, direct=True)
        try:
            consumer._handle(packet(amp=0), NOW, os.getpid())
            def rumble(stamp, seq):
                event = dict(schema=1, event='moonlight_feedback', kind='grip', player=0,
                             low=65535, high=10000, duration_ms=100, monotonic_ns=stamp,
                             sequence=seq, pid=os.getpid(), physical_forwarded=False)
                consumer._handle(json.dumps(event).encode(), stamp, os.getpid())
                consumer._fill_rumble(stamp)
            rumble(NOW + 100_000_000, 1)
            self.assertEqual(consumer.source, 'pcm')
            # A further valid zero packet refreshes the PCM priority window.
            consumer._handle(packet(amp=0, stamp=NOW+400_000_000), NOW+400_000_000, os.getpid())
            rumble(NOW+600_000_000, 2)
            self.assertEqual(consumer.source, 'pcm')
            consumer.feed.ready[:] = [(0.123, 0.123)] * 24
            rumble(NOW+1_000_000_000, 3)
            self.assertEqual(consumer.source, 'rumble')
            self.assertNotIn((0.123, 0.123), consumer.feed.ready)
            consumer._handle(packet(amp=0, stamp=NOW+1_010_000_000), NOW+1_010_000_000, os.getpid())
            self.assertEqual(consumer.source, 'pcm')
            self.assertTrue(all(pair == (0.0, 0.0) for pair in consumer.feed.ready))
        finally:
            consumer.close()

    def test_pcm_diagnostics_distinguish_zero_packets_and_invalid_input(self):
        self.send(packet(amp=0))
        self.send(packet(sequence=1, amp=100))
        self.send(b'bad')
        self.assertEqual(self.consumer.stats['accepted'], 2)
        self.assertEqual(self.consumer.stats['nonzero_packets'], 1)
        self.assertEqual(self.consumer.stats['rejected'], 1)
        self.assertEqual(self.consumer.stats['reject_reasons']['short_header'], 1)
        self.assertIsNotNone(self.consumer.stats['last_accepted_monotonic_ns'])

    def test_pcm_rejections_identify_protocol_player_and_time(self):
        cases = ((packet(magic=b'BAD!'), 'pcm_protocol'),
                 (packet(slot=1), 'pcm_player_mismatch'),
                 (packet(stamp=NOW-250_000_001), 'pcm_stale'),
                 (packet(stamp=NOW+1), 'pcm_future'))
        for raw, reason in cases:
            with self.subTest(reason=reason):
                self.consumer._handle(raw, NOW)
                self.assertEqual(self.consumer.stats['reject_reasons'][reason], 1)
        self.consumer._handle(packet(stamp=NOW-250_000_000), NOW)
        self.assertEqual(self.consumer.stats['accepted'], 1)

    def test_pcm_interruption_without_fallback_clears_old_mapped_samples(self):
        self.consumer._handle(packet(), NOW)
        self.assertEqual(self.consumer.source, 'pcm')
        self.consumer.feed.ready[:] = [(0.1, 0.1)] * 24
        self.consumer._fill_rumble(NOW + 500_000_001)
        self.assertEqual(self.consumer.source, 'waiting')
        self.assertEqual(self.consumer.feed.ready, [])
        self.assertEqual(self.consumer.stats['source_transitions'], 2)

    def test_inherited_socket_survives_round_close_and_receives_between_rounds(self):
        path=os.path.join(self.tmp.name,'shared.sock')
        owner=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
        owner.bind(path);os.chmod(path,0o600)
        inode=os.stat(path).st_ino
        try:
            first=plc.PcmLiveConsumer(path,0,.2,socket_fd=owner.fileno())
            self.tx.sendto(packet(sequence=1),path)
            first.poll(timeout=1,now_ns=NOW+1000)
            self.assertEqual(first.stats['accepted'],1)
            first.close()
            self.assertEqual(os.stat(path).st_ino,inode)
            self.tx.sendto(packet(sequence=2),path)
            second=plc.PcmLiveConsumer(path,0,.2,socket_fd=owner.fileno())
            second.poll(timeout=1,now_ns=NOW+2000)
            self.assertEqual(second.stats['accepted'],1)
            second.close()
            self.assertEqual(os.stat(path).st_ino,inode)
            self.assertGreaterEqual(owner.fileno(),0)
        finally:
            owner.close();os.unlink(path)

    def test_direct_mode_accepts_packet_whose_pid_matches_kernel_credential(self):
        direct = plc.PcmLiveConsumer(os.path.join(self.tmp.name, 'direct.sock'), 0, 0.2, direct=True)
        try:
            self.tx.sendto(packet(pid=os.getpid()), str(direct.path))
            direct.poll(timeout=1.0, now_ns=NOW + 1000)
            self.assertEqual(direct.stats['accepted'], 1)
            self.assertNotIn('credential_mismatch', direct.stats)
        finally:
            direct.close()

    def test_direct_mode_rejects_spoofed_header_pid(self):
        direct = plc.PcmLiveConsumer(os.path.join(self.tmp.name, 'spoof.sock'), 0, 0.2, direct=True)
        try:
            self.tx.sendto(packet(pid=os.getpid() + 1), str(direct.path))
            direct.poll(timeout=1.0, now_ns=NOW + 1000)
            self.assertEqual(direct.stats['accepted'], 0)
            self.assertEqual(direct.stats['credential_mismatch'], 1)
        finally:
            direct.close()

    def test_direct_flag_must_be_boolean(self):
        with self.assertRaises(ValueError):
            plc.PcmLiveConsumer(os.path.join(self.tmp.name, 'bad.sock'), 0, 0.2, direct='yes')

    def test_valid_packets_reach_feed_and_match_direct_stream(self):
        raws = [packet(sequence=i, stamp=NOW + i * 1000) for i in range(4)]
        for raw in raws:
            self.send(raw)
        self.assertEqual({k: self.consumer.stats[k] for k in ('accepted', 'rejected', 'frames')},
                         {'accepted': 4, 'rejected': 0, 'frames': 960})
        frames = []
        for raw in raws:
            payload = raw[HEADER.size:]
            frames += list(zip(*[iter(struct.unpack('<' + 'hh' * 240, payload))] * 2))
        direct = PcmStream(0.2)
        expected = direct.push(frames) + direct.flush()
        self.consumer.feed.close()
        got = []
        while len(got) < len(expected):
            got.extend(self.consumer.feed.take(8))
        self.assertEqual(got[:len(expected)], expected)

    def test_bad_packets_rejected_not_fed(self):
        self.send(packet(magic=b'NOPE'))
        self.send(packet(slot=3))
        self.send(packet(stamp=NOW - 300_000_000), now_ns=NOW)   # 300 ms old: stale
        self.send(packet(frames=241))
        self.send(b'short')
        self.assertEqual(self.consumer.stats['accepted'], 0)
        self.assertEqual(self.consumer.stats['rejected'], 5)
        self.assertEqual(self.consumer.feed.received, 0)

    def test_packet_stamped_during_wait_is_fresh_when_time_taken_at_receive(self):
        # Caller does not pass now_ns: the consumer must timestamp at receive, after
        # select() returns, so a packet sent while it waited is not "from the future".
        stamp = __import__('time').monotonic_ns()
        self.tx.sendto(packet(stamp=stamp), self.path)
        self.assertEqual(self.consumer.poll(timeout=1.0), 1)
        self.assertEqual(self.consumer.stats['accepted'], 1)
        self.assertEqual(self.consumer.stats['rejected'], 0)

    def test_poll_without_traffic_returns_immediately(self):
        self.assertEqual(self.consumer.poll(timeout=0.0), 0)

    def test_socket_is_private_and_removed_on_close(self):
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), '0o600')
        self.consumer.close()
        self.assertFalse(os.path.exists(self.path))
        self.consumer = plc.PcmLiveConsumer(self.path, 0, 0.2)



class Bounded(unittest.TestCase):
    def test_backlog_drains_across_calls_not_in_one(self):
        import tempfile as tf, socket as so
        tmp = tf.TemporaryDirectory(); os.chmod(tmp.name, 0o700)
        path = os.path.join(tmp.name, 'b.sock')
        c = plc.PcmLiveConsumer(path, 0, 0.2)
        tx = so.socket(so.AF_UNIX, so.SOCK_DGRAM)
        for seq in range(10):
            tx.sendto(packet(sequence=seq, stamp=__import__('time').monotonic_ns()), path)
        self.assertEqual(c.poll(timeout=1.0, max_datagrams=4), 4)
        self.assertEqual(c.poll(timeout=0.0, max_datagrams=4), 4)
        self.assertEqual(c.poll(timeout=0.0, max_datagrams=4), 2)
        self.assertEqual(c.stats['accepted'], 10)
        tx.close(); c.close(); tmp.cleanup()

    def test_rejects_bad_max(self):
        import tempfile as tf
        tmp = tf.TemporaryDirectory(); os.chmod(tmp.name, 0o700)
        c = plc.PcmLiveConsumer(os.path.join(tmp.name, 'x.sock'), 0, 0.2)
        for bad in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                c.poll(max_datagrams=bad)
        c.close(); tmp.cleanup()


if __name__ == '__main__':
    unittest.main()
