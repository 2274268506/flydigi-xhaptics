# SPDX-License-Identifier: GPL-3.0-or-later
"""Credential-checked Moonlight datagram input for the DSP native-rumble mixer."""
import socket
import struct
import time
from feedback_protocol import validate_grip_event, rejection_reason
from native_rumble import NativeRumbleFeed
from safety_limits import SAMPLE_CAP


class MoonlightRumbleFeed(NativeRumbleFeed):
    def __init__(self, receiver, player=0, native_gain=.5, mix_policy='overlay'):
        super().__init__(mode='overlay', native_gain=native_gain, sample_cap=SAMPLE_CAP, mix_policy=mix_policy)
        self.receiver = receiver
        self.player = player
        self.sequences = {}
        self.accepted = self.rejected = 0
        self.reject_reasons = {}
        receiver.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        receiver.setblocking(False)

    def poll(self, now_ns=None):
        now_ns = time.monotonic_ns() if now_ns is None else now_ns
        for _ in range(4):
            try:
                raw, ancillary, flags, _ = self.receiver.recvmsg(4096, socket.CMSG_SPACE(12))
            except BlockingIOError:
                break
            try:
                credentials = next(value for level, kind, value in ancillary
                                   if level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS)
                if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                    raise ValueError('truncated event')
                pid, uid, _ = struct.unpack('3i', credentials[:12])
                event = validate_grip_event(raw, uid, pid, self.player, now_ns, self.sequences)
                if event is None:
                    continue
                self.rumble.update(round(event['low'] * 255 / 65535), round(event['high'] * 255 / 65535),
                                   event['monotonic_ns'] / 1e9)
                self.expiry = event['expiry_monotonic_ns'] / 1e9
                self.accepted += 1
            except (ValueError, TypeError, StopIteration, struct.error) as exc:
                self.rejected += 1
                reason = rejection_reason(exc)
                self.reject_reasons[reason] = self.reject_reasons.get(reason, 0) + 1

    def mix(self, pairs, now):
        self.poll()
        if now >= getattr(self, 'expiry', 0):
            self.rumble.left = self.rumble.right = 0
        return super().mix(pairs, now)

    def stats(self):
        return {**super().stats(), 'source':'moonlight', 'accepted':self.accepted, 'rejected':self.rejected, 'reject_reasons':dict(self.reject_reasons)}
