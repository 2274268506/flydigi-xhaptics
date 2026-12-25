# SPDX-License-Identifier: GPL-3.0-or-later
"""Live consumer of observer-forwarded raw PCM; feeds PcmFeed. No HID output.

The observer validates each client packet (identity, player slot, format,
freshness) before forwarding its bytes unchanged to this private socket. Here
each datagram is validated again with decode_packet. The client pid is taken
from the packet header because the forwarder's socket credential is the
observer, not the client. Packets failing any check are counted and dropped.
"""
import os
import math
import select
import socket
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from haptic_pcm_record import HEADER, decode_packet, PcmPacketError  # noqa: E402
from moonlight_feedback import open_forward  # noqa: E402
from pcm_grip_map import PcmFeed  # noqa: E402
from pcm_source import SourcePolicy
from feedback_protocol import local_uid, validate_grip_event, rejection_reason


class PcmLiveConsumer:
    """direct=False (default): the observer forwards packets; its PID is the socket
    credential, so the packet's PID is trusted as before.
    direct=True: the Moonlight client sends straight here; the kernel credential PID
    must equal the packet PID, otherwise the packet is rejected.
    """

    def __init__(self, path, player, pcm_gain, shaping='hard', direct=False, socket_fd=None, rumble_fallback=True):
        if not isinstance(direct, bool):
            raise ValueError('direct must be a boolean')
        self.player = player
        self.direct = direct
        self.path = open_forward(path)
        self.owns_path = socket_fd is None
        if socket_fd is None:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC)
            self.sock.bind(str(self.path))
            os.chmod(self.path, 0o600)
        else:
            self.sock = socket.socket(fileno=os.dup(socket_fd))
            if (self.sock.family != socket.AF_UNIX or self.sock.type & socket.SOCK_DGRAM != socket.SOCK_DGRAM
                    or self.sock.getsockname() != str(self.path)):
                self.sock.close()
                raise ValueError('inherited PCM socket does not match the private endpoint')
        if direct:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        self._init_mapping(pcm_gain, shaping, rumble_fallback)

    def _init_mapping(self, pcm_gain, shaping, rumble_fallback):
        self.feed = PcmFeed(pcm_gain, shaping)
        self.stats = {'accepted': 0, 'rejected': 0, 'frames': 0, 'nonzero_packets': 0,
                      'last_accepted_monotonic_ns': None, 'reject_reasons': {}}
        self._pending_credentials = None
        from rumble_mapping import RumbleMapping
        self.rumble_mapping = RumbleMapping()
        self.rumble_sequences = {}
        self.rumble = None
        self.fallback_frame = 0
        self.pcm_seen = False
        self.sources = SourcePolicy()
        self.rumble_fallback = rumble_fallback
        self.fallback_tick = None

    def _reject(self, reason):
        self.stats['rejected'] += 1
        reasons = self.stats['reject_reasons']
        reasons[reason] = reasons.get(reason, 0) + 1

    @property
    def source(self):
        return self.sources.current

    def _handle(self, raw, now_ns, credential_pid=None):
        if self.direct and raw.startswith(b'{'):
            if not self.rumble_fallback:
                return
            try:
                event = validate_grip_event(raw, local_uid(), credential_pid, self.player, now_ns, self.rumble_sequences)
                if event is not None:
                    self.rumble = (event['low'], event['high'], event['expiry_monotonic_ns'])
                    if self.source == 'rumble' and (not (event['low'] or event['high']) or now_ns >= self.rumble[2]):
                        self._clear_fallback()
                    self.stats['rumble_events'] = self.stats.get('rumble_events', 0) + 1
            except (ValueError, TypeError) as exc:
                self._reject(rejection_reason(exc))
            return
        if len(raw) < HEADER.size:
            self._reject('short_header')
            return
        sender = HEADER.unpack_from(raw)[4]
        if self.direct and credential_pid != sender:
            # The kernel says which process sent this; a mismatched header PID is spoofing.
            self._reject('credential_mismatch')
            self.stats['credential_mismatch'] = self.stats.get('credential_mismatch', 0) + 1
            return
        try:
            meta, payload = decode_packet(raw, local_uid(), sender, self.player, now_ns)
        except PcmPacketError as exc:
            self._reject(exc.reason)
            self.stats['last_reject_age_ms'] = round((now_ns - HEADER.unpack_from(raw)[7]) / 1e6, 1)
            return
        count = len(payload) // 4
        frames = list(zip(*[iter(struct.unpack('<' + 'hh' * count, payload[:count * 4]))] * 2))
        if self.sources.pcm_received(now_ns):
            self.feed.reset_mapping()
        if not self.pcm_seen:
            marker = getattr(self, 'pcm_seen_marker', None)
            if marker is not None:
                marker.touch(mode=0o600, exist_ok=True)
        self.pcm_seen = True
        self.feed.push_frames(frames)
        self.stats['accepted'] += 1
        self.stats['frames'] += count
        self.stats['nonzero_packets'] += int(any(payload))
        self.stats['last_packet_nonzero'] = bool(any(payload))
        self.stats['last_accepted_monotonic_ns'] = time.monotonic_ns()
        self.stats['last_packet_monotonic_ns'] = meta['monotonic_ns']

    def poll(self, timeout=0.0, now_ns=None, max_datagrams=4):
        """Handle at most `max_datagrams` queued datagrams per call.

        Each packet costs about 2.7 ms to map, so an unbounded drain of a backlog
        would stall the output scheduler. The rest is handled on later calls.
        """
        if isinstance(max_datagrams, bool) or not isinstance(max_datagrams, int) or max_datagrams < 1:
            raise ValueError('max_datagrams must be a positive integer')
        ready, _, _ = select.select([self.sock], [], [], timeout)
        if not ready:
            self._fill_rumble(now_ns if now_ns is not None else time.monotonic_ns())
            return 0
        handled = 0
        self.sock.setblocking(False)
        while handled < max_datagrams:
            try:
                raw, ancillary, flags, _ = self.sock.recvmsg(4096, socket.CMSG_SPACE(struct.calcsize('3i')))
            except BlockingIOError:
                break
            credential_pid = None
            for level, kind, value in ancillary:
                if level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS:
                    credential_pid = struct.unpack('3i', value[:12])[0]
            if flags & socket.MSG_TRUNC or flags & socket.MSG_CTRUNC:
                self._reject('truncated_datagram_or_credentials')
                handled += 1
                continue
            self._handle(raw, now_ns if now_ns is not None else time.monotonic_ns(), credential_pid)
            handled += 1
        self._fill_rumble(now_ns if now_ns is not None else time.monotonic_ns())
        return handled

    def discard_pending(self, limit=256):
        """Bounded round-boundary reset; do not map pre-admission input."""
        if type(limit) is not int or limit < 1:
            raise ValueError('limit must be a positive integer')
        self.sock.setblocking(False)
        discarded = 0
        for _ in range(limit):
            try:
                self.sock.recv(4096)
            except BlockingIOError:
                break
            discarded += 1
        pairs = len(self.feed.ready)
        self._clear_fallback()
        self.rumble = None
        return {'datagrams': discarded, 'mapped_pairs': pairs, 'limit_reached': discarded == limit}

    def _clear_fallback(self):
        self.rumble_mapping.reset()
        self.feed.reset_mapping()
        self.fallback_tick = None

    def _fill_rumble(self, now_ns):
        valid = self.rumble is not None and now_ns < self.rumble[2]
        if self.sources.update(now_ns, valid, self.rumble_fallback):
            self._clear_fallback()
        self.stats['source_transitions'] = self.sources.transitions
        self.stats['source'] = self.source
        if not valid:
            self.rumble = None
        if self.source != 'rumble':
            return
        left, right, expiry = self.rumble
        if self.fallback_tick is not None and now_ns - self.fallback_tick < 8_000_000:
            return
        self.fallback_tick = now_ns
        frames=[]
        for i, (mapped_left, mapped_right) in enumerate(self.rumble_mapping.block(left, right)):
            t=(self.fallback_frame+i)/48000
            frames.append((int(32767*mapped_left*math.sin(2*math.pi*65*t)),
                           int(32767*mapped_right*math.sin(2*math.pi*150*t))))
        self.fallback_frame += 384
        self.feed.push_frames(frames)
        self.stats['rumble_fallback_blocks'] = self.stats.get('rumble_fallback_blocks', 0) + 1

    def close(self):
        self.feed.close()
        self.sock.close()
        if not self.owns_path:
            return
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
