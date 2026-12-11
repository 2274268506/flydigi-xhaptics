# SPDX-License-Identifier: GPL-3.0-or-later
"""Observe only the patched Moonlight's feedback datagrams; no device APIs."""
import argparse
import json
import os
from pathlib import Path
import select
import socket
import stat
import struct
import time
from contextlib import nullcontext
from haptic_pcm_record import decode_packet
from adaptive_trigger_map import map_trigger_event

from feedback_protocol import PCM_DIAGNOSTIC_REASONS, validate_event


def open_forward(path):
    """Validate the destination of the PCM fan-out (sender side).

    The consumer binds this path as the receiver; the observer only sends to it
    and never binds it. So the path must be in a user-owned 0700 directory, must
    not be a symlink, and if it already exists it must be a socket owned by this
    user (left by the consumer). Regular files and foreign objects are refused.
    """
    path = Path(path).absolute()
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise ValueError('forward socket parent must be a private user-owned directory (0700)')
    if path.is_symlink() or len(os.fsencode(path)) >= 108:
        raise ValueError('PCM forward path must not be a symlink and must be a short Unix socket path')
    if path.exists():
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('PCM forward path exists and is not this user\'s socket')
    return path


def forward_pcm(sender, target, raw, failures=None):
    """Send one validated XHPC datagram without blocking. Returns True if queued.

    A full or absent consumer drops the packet; the caller counts the drop. The
    observer never waits on the consumer.
    """
    try:
        sender.sendto(raw, str(target))
        return True
    except (BlockingIOError, FileNotFoundError, ConnectionRefusedError) as exc:
        if failures is not None:
            reason = 'queue_full' if isinstance(exc, BlockingIOError) else 'consumer_unavailable'
            failures[reason] = failures.get(reason, 0) + 1
        return False


def observe(path, seconds, player, *, wait_seconds=0, start_fd=None, record=None, pcm_recorder=None,
            forward_pcm_to=None, ready_callback=None, live_stats=None):
    # Continuous forwarding runs for an hour at most; ordinary observation stays at 120 s.
    limit = 3600 if forward_pcm_to is not None else 120
    if not 0 <= seconds <= limit or not 0 <= wait_seconds <= 600:
        raise ValueError('observation seconds must be 0..%d (0 unlimited), preparation wait 0..600' % limit)
    path = Path(path).absolute()
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise ValueError('socket parent must be a private user-owned directory (0700)')
    if path.exists() or path.is_symlink() or len(os.fsencode(path)) >= 108:
        raise ValueError('use a fresh short Unix socket path; existing path will not be removed')
    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC)
    forward_sock = None
    if forward_pcm_to is not None:
        forward_pcm_to = open_forward(forward_pcm_to)
        forward_sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC)
        forward_sock.setblocking(False)
    bound = False
    bound_identity = None
    counts = dict(accepted=0,rejected=0,grip=0,trigger=0,adaptive=0,adaptive_blocked=0,pcm_blocked=0,
                  pcm_observed=0,pcm_diagnostic=0,pcm_frames=0,pcm_nonzero_packets=0,pcm_nonzero_samples=0,
                  pcm_peak_left=0,pcm_peak_right=0,speaker_blocked=0,steam_blocked=0,settings_blocked=0,nonzero=0,
                  pcm_forwarded=0,pcm_forward_dropped=0)
    sequences = {}
    diagnostic_samples = {}
    ready_at = time.monotonic()
    started_at = None
    started_by = None
    recording_started = False
    stop_reason = 'waiting_timeout'
    waiting_rejected = 0
    def emit(event):
        if record is None or record(event) is not False:
            print(json.dumps(event), flush=True)
    def start(reason):
        nonlocal started_at, started_by
        started_at = time.monotonic()
        started_by = reason
        emit({'event':'observation_started','started_by':reason,'seconds':seconds,
              'waited_seconds':round(started_at-ready_at,3),'no_device_output':True})
    try:
        server.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
        server.bind(str(path));bound=True;os.chmod(path,0o600)
        info = path.lstat();bound_identity = (info.st_dev,info.st_ino)
        ready_at=time.monotonic()
        if ready_callback is not None:
            ready_callback(str(path))
        emit({'event':'observer_ready','socket':str(path),'player':player,'no_device_output':True,
              'phase':'waiting' if wait_seconds else 'observing','wait_limit_seconds':wait_seconds,
              'observation_seconds':seconds,'manual_start_available':start_fd is not None})
        if not wait_seconds:
            start('immediate')
        while True:
            deadline=(started_at+seconds if seconds else None) if started_at is not None else ready_at+wait_seconds
            if live_stats is not None:
                live_stats['phase'] = 'observing' if started_at is not None else 'waiting'
                live_stats['remaining_seconds'] = max(0, deadline-time.monotonic()) if deadline is not None else None
            if deadline is not None and time.monotonic()>=deadline:
                stop_reason='duration_limit' if started_at is not None else 'waiting_timeout'
                break
            readers=[server]
            if started_at is None and start_fd is not None:readers.append(start_fd)
            readable,_,_=select.select(readers,[],[],min(.1,max(0,deadline-time.monotonic())) if deadline is not None else .1)
            if start_fd is not None and start_fd in readable:
                data=os.read(start_fd,1024)
                if b'\n' in data or b'\r' in data:
                    start('manual_enter')
                elif not data:
                    start_fd=None # EOF never starts or resets the observation.
            if server not in readable:continue
            raw,ancillary,flags,_=server.recvmsg(4096,socket.CMSG_SPACE(12))
            credentials=next((value for level,kind,value in ancillary
                              if level==socket.SOL_SOCKET and kind==socket.SCM_CREDENTIALS),None)
            try:
                if flags & (socket.MSG_TRUNC|socket.MSG_CTRUNC) or credentials is None:
                    raise ValueError('truncated/uncredentialed feedback')
                pid,uid,_=struct.unpack('3i',credentials[:12])
                if raw.startswith(b'XHPC'):
                    if pcm_recorder is None and forward_sock is None:
                        raise ValueError('raw PCM recording or forwarding was not explicitly enabled')
                    meta,payload=decode_packet(raw,uid,pid,player,time.monotonic_ns())
                    if forward_sock is not None:
                        if started_at is None:
                            start('first_valid_forwarded_pcm')
                        if live_stats is not None:
                            live_stats['received'] += 1
                            live_stats['last_valid_monotonic_ns'] = time.monotonic_ns()
                        if forward_pcm(forward_sock,forward_pcm_to,raw,
                                       live_stats.setdefault('forward_failures', {}) if live_stats is not None else None):counts['pcm_forwarded']+=1
                        else:counts['pcm_forward_dropped']+=1
                        if live_stats is not None:
                            live_stats['forwarded'] = counts['pcm_forwarded']
                            live_stats['forward_dropped'] = counts['pcm_forward_dropped']
                    if pcm_recorder is None:
                        continue  # forwarding-only: no recording window, no statistics window
                    nonzero=any(payload)
                    if not recording_started:
                        # Raw capture begins only on the first NONZERO frame, so a
                        # preceding legacy grip/trigger feedback cannot start a
                        # silent recording window.
                        if not nonzero:
                            continue
                        recording_started=True
                    if started_at is None:
                        start('first_nonzero_pcm_record')
                    pcm_recorder.add(raw,uid,pid,player,time.monotonic_ns())
                    continue
                event=validate_event(raw,uid,pid,player,time.monotonic_ns(),sequences)
                if event['kind']=='pcm_diagnostic':
                    counts['pcm_diagnostic']+=1
                    reason=event['reason']
                    diagnostic_samples[reason]=diagnostic_samples.get(reason,0)+1
                    emit(event)
                    continue # Diagnostics alone are not observed game feedback.
                if event['kind']=='adaptive':
                    counts['adaptive']+=1
                    # Decoded preview only: triggers are binary (press gating), so
                    # no samples are emitted here; the target press state is not
                    # known from this feedback channel.
                    try:
                        preview=map_trigger_event(event['valid_flags'],event['left_type'],event['left_hex'],
                                                  event['right_type'],event['right_hex'])
                        event['trigger_preview']={side:{k:preview[side][k] for k in
                            ('character','level','frequency_hz','trigger_sample')} for side in ('left','right')}
                    except ValueError as exc:
                        event['trigger_preview_error']=str(exc)
                    emit(event)
                    continue # Adaptive-trigger metadata does not start a PCM window.
                if started_at is None:
                    start('first_valid_feedback')
                counts['accepted']+=1;counts[event['kind']]+=1
                counts['nonzero']+=bool(event['low'] or event['high'])
                if event['kind']=='pcm_observed':
                    counts['pcm_frames']+=event['pcm_frames']
                    counts['pcm_nonzero_packets']+=event['nonzero_samples']>0
                    counts['pcm_nonzero_samples']+=event['nonzero_samples']
                    counts['pcm_peak_left']=max(counts['pcm_peak_left'],event['peak_left'])
                    counts['pcm_peak_right']=max(counts['pcm_peak_right'],event['peak_right'])
                emit(event)
            except (ValueError,TypeError,struct.error):
                if live_stats is not None:
                    live_stats['rejected'] += 1
                if started_at is None:waiting_rejected+=1
                else:counts['rejected']+=1
    except KeyboardInterrupt:
        stop_reason='interrupted'
    finally:
        server.close()
        if forward_sock is not None:
            forward_sock.close()
        if bound:
            try:
                current = path.lstat()
                if (current.st_dev,current.st_ino) == bound_identity:
                    path.unlink()
            except FileNotFoundError:
                pass
    summary={'event':'observer_summary','classification':'feedback observation only; no capture/input/HID/motor output',
             'observation_started':started_at is not None,'started_by':started_by,'stop_reason':stop_reason,
             'waited_seconds':round((started_at if started_at is not None else time.monotonic())-ready_at,3),
             'observed_seconds':round(time.monotonic()-started_at,3) if started_at is not None else 0,
             'waiting_rejected':waiting_rejected,'pcm_diagnostic_samples':diagnostic_samples,**counts}
    if live_stats is not None:
        live_stats.update(phase='finished', stop_reason=stop_reason, remaining_seconds=0)
    if pcm_recorder is not None:summary['pcm_recording']=pcm_recorder.stats()
    if record is not None:record(summary)
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('--listen',action='store_true',help='Explicitly start feedback-only observation')
    parser.add_argument('--socket',type=Path,required=True)
    parser.add_argument('--player',type=int,default=0,choices=range(16))
    parser.add_argument('--seconds',type=int,default=30)
    parser.add_argument('--forward-pcm',type=Path,default=None,help='Optional private socket for validated raw PCM fan-out (default off)')
    args=parser.parse_args()
    if not args.listen or not 1<=args.seconds<=120:parser.error('requires --listen and seconds1..120')
    try:
        with nullcontext():  # feedback observation never drives output; the run owns the lease
            print(json.dumps(observe(args.socket,args.seconds,args.player,forward_pcm_to=args.forward_pcm)))
    except (OSError,ValueError) as exc:parser.error(str(exc))


if __name__=='__main__':main()
