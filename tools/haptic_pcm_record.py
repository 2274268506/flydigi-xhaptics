# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit bounded haptic PCM recording; not microphone/game-audio recording.

Raw interleaved actuator S16LE at48kHz plus an index retaining sequence gaps.
No playback, resampling, controller access or original file overwrite here.
"""
from feedback_protocol import local_uid
import hashlib
import os
from pathlib import Path
import struct

HEADER = struct.Struct('<4sBBHIIQQ')
MAX_SECONDS = 60
MAX_PACKETS = 12000   # 60 s of 240-frame packets at 48 kHz


class PcmPacketError(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__('invalid raw PCM packet: ' + reason)


def decode_packet(raw, uid, pid, player, now_ns):
    if uid != local_uid():
        raise PcmPacketError('pcm_foreign_uid')
    if not HEADER.size <= len(raw) <= HEADER.size + 960:
        raise PcmPacketError('pcm_packet_size')
    magic, version, slot, frames, sender, sequence, generation, stamp = HEADER.unpack_from(raw)
    checks = ((magic == b'XHPC' and version == 1, 'pcm_protocol'),
              (slot == player, 'pcm_player_mismatch'), (sender == pid, 'pcm_sender_mismatch'),
              (1 <= frames <= 240, 'pcm_frame_count'), (generation >= 1, 'pcm_generation'),
              (len(raw) == HEADER.size + frames*4, 'pcm_payload_size'),
              (now_ns >= stamp, 'pcm_future'), (now_ns-stamp <= 250_000_000, 'pcm_stale'))
    for valid, reason in checks:
        if not valid:
            raise PcmPacketError(reason)
    return {'pid':pid,'player':slot,'frames':frames,'pcm_sequence':sequence,
            'slot_generation':generation,'monotonic_ns':stamp},raw[HEADER.size:]


class PcmRecorder:
    def __init__(self, directory, seconds):
        if type(seconds) is not int or not 1 <= seconds <= MAX_SECONDS:
            raise ValueError('raw haptic PCM recording requires explicit seconds 1..%d' % MAX_SECONDS)
        self.directory=Path(directory)
        self.directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        directory_stat=self.directory.lstat()
        if (self.directory.is_symlink() or directory_stat.st_uid!=os.getuid() or
                directory_stat.st_mode & 0o077):
            raise ValueError('raw PCM directory must be a private user-owned directory (0700)')
        self.seconds=seconds
        flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC
        fd=os.open(self.directory/'haptics.s16le',flags,0o600)
        self.file=os.fdopen(fd,'wb')
        self.frames=0;self.packets=[];self.gaps=[];self.rejected=0;self.limited=0
        self.first_stamp=None;self.last_sequence=None;self.owner=None
        self.hash=hashlib.sha256()

    def add(self, raw, uid, pid, player, now_ns):
        metadata,payload=decode_packet(raw,uid,pid,player,now_ns)
        owner=(pid,player,metadata['slot_generation'])
        if self.owner is not None and owner != self.owner:
            self.rejected+=1
            raise ValueError('raw PCM sender or connection generation changed')
        sequence=metadata['pcm_sequence']
        if self.last_sequence is not None:
            distance=(sequence-self.last_sequence)&0xffffffff
            if distance==0 or distance>=0x80000000:
                self.rejected+=1
                raise ValueError('raw PCM replay or out-of-order packet')
        else:distance=1
        stamp=metadata['monotonic_ns']
        if self.first_stamp is not None and stamp < self.packets[-1]['monotonic_ns']:
            raise ValueError('raw PCM time moved backwards')
        if (self.frames+metadata['frames']>self.seconds*48000 or len(self.packets)>=MAX_PACKETS or
            (self.first_stamp is not None and stamp-self.first_stamp>=self.seconds*1_000_000_000)):
            self.limited+=1
            return False
        if distance!=1:self.gaps.append({'after_packet':len(self.packets)-1,'missing_sequences':distance-1})
        metadata['offset_frames']=self.frames
        self.file.write(payload);self.hash.update(payload)
        self.packets.append(metadata);self.frames+=metadata['frames']
        self.owner=owner;self.last_sequence=sequence
        if self.first_stamp is None:self.first_stamp=stamp
        return True

    def stats(self):
        return {'enabled':True,'format':'s16le','rate':48000,'channels':2,
                'frames':self.frames,'sample_seconds':self.frames/48000,'limit_seconds':self.seconds,
                'packets':len(self.packets),'bytes':self.frames*4,'sha256':self.hash.hexdigest(),
                'gaps':self.gaps,'continuous_sequences':not self.gaps,'rejected':self.rejected,
                'limited_packets':self.limited,'path':'haptics.s16le',
                'scope':'native actuator PCM only, not audible game mix; continuity does not prove timing quality'}

    def close(self):
        self.file.flush()
        self.file.close()
        from session_record import atomic_json
        atomic_json(self.directory/'haptics-index.json',dict(self.stats(),packet_index=self.packets))
