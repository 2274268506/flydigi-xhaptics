#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded cycles with an exact session journal and cooperative output lease.

No capture or hardware is started by inspecting the journal. Actual operation
still requires an explicit invocation; hardware requires --run --rumble-off.
"""
import argparse
import json
import os
import math
from pathlib import Path
import resource
import signal
import select
import socket
import stat
import subprocess
import sys
import threading
import time
from collections import deque

from live_grip import ROOT, playback_nodes
from start_moonlight import build_command, build_pcm_command, pcm_gain_from_profile, resolve, native_trigger_args, dsp_mix_args


def pcm_gain_value(profile, args):
    """Command line wins when given; otherwise the profile value (validated); otherwise 0.3."""
    if args.pcm_gain is not None:
        return args.pcm_gain
    return pcm_gain_from_profile(profile, 0.3)
from output_owner import output_lease
from session_record import Configuration, SessionRecord, identifier, cycle_result, SESSION_ID
from audio_sources import AudioSourceUnavailable, validation_nodes
from native_proxy import ProxyProcess, require_overlay_available


class ParentLifecycle:
    """An inherited pipe closes on UI service death; never targets another PID."""
    def __init__(self, fd, stop):
        self.fd, self.stop = fd, stop
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            raise ValueError('UI lifecycle fd must be a pipe')
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def check(self):
        if select.select([self.fd], [], [], 0)[0]:
            os.read(self.fd, 1)  # EOF or unexpected input both request shutdown.
            self.stop()
            return False
        return True

    def watch(self):
        while not self.done.wait(.1):
            if not self.check():
                return

    def start(self):
        if self.check():
            self.thread.start()

    def close(self):
        self.done.set()
        if self.thread.ident is not None:
            self.thread.join()
        os.close(self.fd)

STREAM_RETRY_DELAY = 2.0
DEVICE_RETRY_DELAY = 2.0
DEVICE_LOSS_HINTS = ('no such device', 'disconnect', 'removed', 'unplug', 'device lost')
IDENTITY_HINTS = ('uuid', 'identity', 'firmware', 'ram', 'slot', 'changed', 'refus')


def _vm_hwm_kb(pid):
    try:
        with open(f'/proc/{pid}/status') as file:
            for line in file:
                if line.startswith('VmHWM:'):
                    return int(line.split()[1])
    except (OSError, ValueError):
        return 0
    return 0


def process_tree_rss_kb(pid):
    """Approximate peak RSS of a child and its direct children (renderers)."""
    total = _vm_hwm_kb(pid)
    try:
        children = Path(f'/proc/{pid}/task/{pid}/children').read_text().split()
    except OSError:
        children = []
    for child in children:
        try:
            total += _vm_hwm_kb(int(child))
        except ValueError:
            pass
    return total


class RecoveryWindow:
    """Allow isolated recoveries while bounding repeated failures in one minute."""
    def __init__(self, limit=3, seconds=60):
        self.limit, self.seconds = limit, seconds
        self.attempts = deque()

    def take(self, now):
        while self.attempts and now - self.attempts[0] >= self.seconds:
            self.attempts.popleft()
        if len(self.attempts) >= self.limit:
            return False
        self.attempts.append(now)
        return True


def classify_cycle(result):
    """Identity/config errors take precedence even when cleanup lost the device."""
    if not result:
        return 'stop'
    if result.get('error_code') in ('device_slot_changed', 'device_identity_changed', 'motor_ram_mismatch', 'device_changed_during_admission'):
        return 'stop'
    error = str(result.get('error') or '').lower()
    if (result.get('ram_unchanged') is False and not result.get('configuration_checks_ignored')) or any(hint in error for hint in IDENTITY_HINTS):
        return 'stop'
    if result.get('cleanup_unavailable_device_lost'):
        return 'retry_device'
    if any(hint in error for hint in DEVICE_LOSS_HINTS):
        return 'retry_device'
    if result.get('stop_reason') == 'pressure_input_lost':
        return 'retry_device'
    return 'stop'


def cycle_decision(returncode, result, stopped, hardware):
    if not result:
        return 'signal' if stopped else 'stop'
    if (stopped and result.get('stop_reason') == 'signal_before_output'
            and result.get('device_admitted') is False and not result.get('error')
            and result.get('cleanup_errors') == [] and not result.get('cleanup_unavailable_device_lost')):
        return 'signal'
    failed = (result.get('error') or result.get('cleanup_errors')
              or result.get('cleanup_unavailable_device_lost')
              or not isinstance(result.get('cleanup_errors'), list)
              or result.get('stop_reason') in ('scheduler_late', 'audio_stalled', 'trigger_audio_stalled',
                                               'trigger_renderer_eof', 'renderer_eof', 'native_proxy_lost', 'pressure_input_lost')
              or (hardware and not result.get('configuration_checks_ignored') and result.get('ram_unchanged') is not True))
    if failed or returncode != 0:
        return 'stop' if stopped else classify_cycle(result)
    if stopped or result.get('stop_reason') in ('signal', 'signal_before_output'):
        return 'signal'
    return 'continue'


def device_present():
    from controller_selection import candidates
    return len(candidates()) >= 1


def effective_profile(profile, args):
    profile = dict(profile)
    for key, argument in (('preset', 'grip_preset'), ('trigger_preset', 'trigger_preset'),
                          ('auto_gain', 'auto_gain'), ('duty_guard', 'duty_guard'), ('voice_vad', 'voice_vad')):
        value = getattr(args, argument)
        if value is not None:
            profile[key] = str(value) if isinstance(value, Path) else value
    return profile


def drain_pcm_queue(receiver, limit=256):
    """Discard at most limit queued datagrams before a new round; never map stale input."""
    receiver.setblocking(False)
    drained = 0
    for _ in range(limit):
        try:
            receiver.recv(4096)
        except BlockingIOError:
            break
        drained += 1
    return {'discarded_datagrams': drained, 'drain_limit': limit,
            'limit_reached': drained == limit}


class Supervisor:
    def __init__(self, args, configuration, record, owner_fd=None, evidence_root=None):
        self.args = args
        self.configuration = configuration
        self.record = record
        self.owner_fd = owner_fd
        self.evidence_root = evidence_root or ROOT / 'evidence'
        self.stopped = threading.Event()
        self.stop_logged = False
        self.child = None
        self.last_resources = None
        self.pcm_receiver = None
        self.pcm_endpoint_identity = None

    def stop(self, *_):
        # Avoid file I/O and Popen locks from a Python signal handler.
        self.stopped.set()

    def note_stop(self):
        if self.stopped.is_set() and not self.stop_logged:
            self.stop_logged = True
            self.record.event('stop_requested')

    def run_child(self, command):
        inherited = (self.owner_fd,) if self.owner_fd is not None else ()
        if self.pcm_receiver is not None:
            inherited += (self.pcm_receiver.fileno(),)
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        child = subprocess.Popen(command, pass_fds=inherited, start_new_session=True)
        self.child = child
        self.last_resources = None
        sent_stop = False
        returncode = None
        max_rss = 0
        try:
            self.record.event('child_started', pid=child.pid)
            while True:
                if self.stopped.is_set() and not sent_stop:
                    self.note_stop()
                    try:
                        child.send_signal(signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    sent_stop = True
                try:
                    returncode = child.wait(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    sample = process_tree_rss_kb(child.pid)
                    if sample:
                        max_rss = max(max_rss, sample)
                    continue
        finally:
            # Never force-kill a hardware owner. Keep its lease until cleanup
            # exits, including when recording or supervision itself fails.
            if child.poll() is None:
                try:
                    child.send_signal(signal.SIGTERM)
                except ProcessLookupError:
                    pass
                child.wait()
            self.child = None
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        self.last_resources = {
            'child_cpu_user_s': round(after.ru_utime - before.ru_utime, 4),
            'child_cpu_sys_s': round(after.ru_stime - before.ru_stime, 4),
            'child_cpu_total_s': round((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime), 4),
            'max_tree_rss_kb': max_rss,
            'scope': 'RUSAGE_CHILDREN delta of the reaped subtree; RSS is sampled VmHWM of the child plus direct children',
        }
        return returncode

    def wait_device(self):
        started = time.monotonic()
        self.record.event('waiting_device')
        while not self.stopped.is_set():
            if device_present():
                self.record.event('device_candidate_returned', settle_seconds=self.args.settle)
                if self.stopped.wait(self.args.settle):
                    break
                return 'retry'
            elapsed = time.monotonic() - started
            if self.args.max_wait and elapsed >= self.args.max_wait:
                return 'no_device_timeout'
            wait = min(DEVICE_RETRY_DELAY, self.args.max_wait - elapsed) if self.args.max_wait else DEVICE_RETRY_DELAY
            self.stopped.wait(max(0, wait))
        self.note_stop()
        return 'signal'

    def run(self):
        self.native_proxy = None
        log = None
        try:
            if getattr(self.args, 'grip_source', 'dsp') == 'pcm' or getattr(self.args, 'moonlight_rumble_socket', None) is not None:
                from moonlight_feedback import open_forward
                endpoint = open_forward(getattr(self.args, 'moonlight_rumble_socket', None) or self.args.pcm_socket)
                self.pcm_receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC)
                self.pcm_receiver.bind(str(endpoint))
                info = endpoint.lstat()
                self.pcm_endpoint_identity = (info.st_dev, info.st_ino)
                os.chmod(endpoint, 0o600)
                if not getattr(self.args, 'pcm_forwarded', False):
                    self.pcm_receiver.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            if self.configuration.effective.get('native_rumble_mode', 'off') == 'overlay':
                require_overlay_available()
                if not self.args.run or self.owner_fd is None:
                    raise ValueError('Native overlay requires explicit --run and an owned output lease')
                log = (self.record.path / 'native-proxy.log').open('wb')
            return self._run(log)
        finally:
            if self.pcm_receiver is not None:
                self.pcm_receiver.close()
                self.pcm_receiver = None
                endpoint = Path(getattr(self.args, 'moonlight_rumble_socket', None) or self.args.pcm_socket)
                try:
                    info = endpoint.lstat()
                    if self.pcm_endpoint_identity == (info.st_dev, info.st_ino):
                        endpoint.unlink()
                except FileNotFoundError:
                    pass
                self.pcm_endpoint_identity = None
            if self.native_proxy is not None:
                self.native_proxy.close()
                self.record.event('native_proxy_closed', physical_ff_forwarded=False)
            if log is not None:
                log.close()

    def _run(self, proxy_log=None):
        args = self.args
        cycle, missing_since = 0, None
        pcm_scheduler_retries = RecoveryWindow()
        while not self.stopped.is_set():
            if args.run and not device_present():
                reason = self.wait_device()
                if reason != 'retry':
                    return reason, 0 if reason == 'signal' else 1
            try:
                self.configuration.check()
            except ValueError as exc:
                self.record.event('configuration_changed', error=str(exc))
                return 'configuration_changed', 1
            try:
                if getattr(args, 'grip_source', 'dsp') == 'pcm':
                    command = build_pcm_command(self.configuration.effective, args.run, args.rumble_off,
                                                args.seconds, pcm_socket=args.pcm_socket,
                                                pcm_gain=pcm_gain_value(self.configuration.effective, args), pcm_wait=args.pcm_wait,
                                                pcm_direct=not getattr(args, 'pcm_forwarded', False))
                else:
                    if self.configuration.effective.get('audio_source_mode', 'application') != 'application':
                        raise ValueError('Global/system audio mode was removed; select the Moonlight playback stream')
                    command = build_command(self.configuration.effective, playback_nodes(), args.run,
                                            args.rumble_off, args.seconds)
            except ValueError as exc:
                if not isinstance(exc, AudioSourceUnavailable) and 'Moonlight playback stream' not in str(exc):
                    self.record.event('profile_error', error=str(exc))
                    return 'profile_error', 1
                if missing_since is None:
                    missing_since = time.monotonic()
                    self.record.event('waiting_stream', detail=str(exc))
                elapsed = time.monotonic() - missing_since
                if args.max_wait and elapsed >= args.max_wait:
                    return 'no_stream_timeout', 0
                wait = min(STREAM_RETRY_DELAY, args.max_wait - elapsed) if args.max_wait else STREAM_RETRY_DELAY
                self.stopped.wait(max(0, wait))
                continue
            except (OSError, subprocess.SubprocessError) as exc:
                self.record.event('metadata_error', error=str(exc))
                return 'metadata_error', 1
            if missing_since is not None:
                self.record.event('stream_available', waited_seconds=time.monotonic() - missing_since)
                missing_since = None
            if self.stopped.is_set():
                break
            if proxy_log is not None:
                if self.native_proxy is None:
                    # Validate this exact baseline before grabbing the input
                    # interface; the motor owner repeats these checks later.
                    from controller_selection import open_verified_controller
                    from readonly_snapshot import ReadOnly
                    from grip_probe import read_ram_verified
                    from flydigi import gpa6
                    baseline = json.loads(resolve(self.configuration.effective['baseline']).read_text())
                    with open_verified_controller(baseline) as controller:
                        with controller.claim():
                            protocol = gpa6.Protocol(ReadOnly(controller))
                            if list(protocol.config_state())[0] != baseline['status_before'][0]:
                                raise ValueError('Active slot changed before native input proxy')
                            read_ram_verified(protocol, dict(baseline, ram={'6': baseline['ram']['6']}))
                    self.native_proxy = ProxyProcess(proxy_log, self.owner_fd)
                    self.record.event('native_proxy_ready', proxy=self.native_proxy.ready)
                if self.native_proxy.process.poll() is not None:
                    return 'native_proxy_lost', 1
                command += ['--native-rumble-socket', str(self.native_proxy.path)]
            if self.pcm_receiver is not None:
                drained = drain_pcm_queue(self.pcm_receiver)
                if getattr(args, 'moonlight_rumble_socket', None) is not None:
                    command += ['--moonlight-rumble-fd', str(self.pcm_receiver.fileno()),
                                '--native-rumble-gain', str(self.configuration.effective.get('native_rumble_gain', .5))]
                    command += dsp_mix_args(self.configuration.effective)
                    command += native_trigger_args(self.configuration.effective)
                else:
                    command += ['--pcm-socket-fd', str(self.pcm_receiver.fileno())]
                command += ['--pcm-status-file', str(self.record.path / 'pcm-live.json'),
                            '--pcm-seen-marker', str(self.record.path / 'pcm-seen')]
                if getattr(args, 'pcm_continuous', False):
                    command += ['--pcm-continuous']
                self.record.pcm_queue_drained(cycle + 1, drained)
            cycle += 1
            run_id = identifier('live-grip')
            command += ['--run-id', run_id, '--session-id', self.record.path.name, '--cycle', str(cycle)]
            if self.owner_fd is not None:
                command += ['--owner-fd', str(self.owner_fd)]
            self.record.cycle_started(cycle, run_id, command)
            print(f'SUPERVISOR_CYCLE {cycle} begin {run_id}', flush=True)
            self.last_resources = None
            try:
                returncode = self.run_child(command)
            except OSError as exc:
                self.record.cycle_finished(cycle, run_id, None, None, 'stop')
                self.record.event('child_launch_error', error=str(exc))
                return 'child_launch_error', 1
            resources = self.last_resources
            try:
                result = cycle_result(self.evidence_root, run_id, self.record.path.name, cycle)
            except (OSError, ValueError) as exc:
                self.record.cycle_finished(cycle, run_id, returncode, None, 'stop', resources=resources)
                self.record.event('invalid_cycle_result', error=str(exc))
                return 'invalid_cycle_result', 1
            decision = cycle_decision(returncode, result, self.stopped.is_set(), args.run)
            recovery_event = None
            recovery_delay = 0
            if (getattr(args, 'grip_source', 'dsp') == 'pcm' and not self.stopped.is_set()
                    and result and result.get('stop_reason') == 'pcm_wait_timeout'
                    and result.get('device_admitted') is False and not result.get('error')
                    and result.get('cleanup_errors') == []):
                decision = 'continue'
                recovery_event = ('waiting_pcm', {'detail': 'no PCM before device admission; waiting again'})
                recovery_delay = 1

            if (getattr(args, 'grip_source', 'dsp') == 'pcm' and not self.stopped.is_set()
                    and result and result.get('stop_reason') == 'scheduler_late'
                    and not result.get('error') and result.get('cleanup_errors') == []
                    and not result.get('cleanup_unavailable_device_lost')
                    and result.get('ram_unchanged') is True):
                if pcm_scheduler_retries.take(time.monotonic()):
                    decision = 'continue'
                    recovery_event = ('pcm_scheduler_retry', {
                        'attempt': len(pcm_scheduler_retries.attempts),
                        'limit': pcm_scheduler_retries.limit, 'window_seconds': pcm_scheduler_retries.seconds,
                        'detail': 'late output ended and cleanup verified; restarting admission'})
                    recovery_delay = .25
                else:
                    self.record.event('pcm_scheduler_retry_exhausted', limit=pcm_scheduler_retries.limit,
                                      window_seconds=pcm_scheduler_retries.seconds)

            self.record.cycle_finished(cycle, run_id, returncode, result, decision, resources=resources)
            self.record.prune_cycles(getattr(args, 'keep_cycles', 0))
            if decision == 'signal':
                self.note_stop()
                return 'signal', 0
            if decision == 'stop':
                return 'missing_cycle_result' if result is None else 'cycle_failed', 1
            if args.cycles and cycle >= args.cycles:
                return ('cycle_limit', 0) if decision == 'continue' else ('cycle_limit_after_failure', 1)
            if recovery_event is not None and not self.stopped.is_set():
                # Publish after cycle_finished so it remains visible during backoff.
                self.record.event(recovery_event[0], **recovery_event[1])
                self.stopped.wait(recovery_delay)
            if decision == 'retry_device':
                reason = self.wait_device()
                if reason != 'retry':
                    return reason, 0 if reason == 'signal' else 1
            else:
                self.stopped.wait(args.gap)
        self.note_stop()
        return 'signal', 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--profile', type=Path, default=ROOT / 'profiles/generic-audio-trigger-candidate.json')
    parser.add_argument('--seconds', type=int, default=30, choices=range(1, 31))
    parser.add_argument('--cycles', type=int, default=0, help='Maximum child attempts; 0 runs until interrupted')
    parser.add_argument('--keep-cycles', type=int, default=0,
                        help='Strip per-write trace from cycles older than N per session; 0 keeps all evidence')
    parser.add_argument('--gap', type=float, default=0.5)
    parser.add_argument('--max-wait', type=float, default=0, help='Seconds to wait for a stream/device; 0 waits forever')
    parser.add_argument('--settle', type=float, default=3.0)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--rumble-off', action='store_true')
    parser.add_argument('--native-rumble-virtual-only', action='store_true',
                        help='Confirm native feedback is routed only to the project virtual controller')
    parser.add_argument('--grip-preset', type=Path)
    parser.add_argument('--grip-source', choices=('dsp', 'pcm'), default='dsp')
    parser.add_argument('--pcm-continuous', action='store_true')
    parser.add_argument('--pcm-socket', type=Path, default=None, help='Private observer forward socket (grip-source pcm)')
    parser.add_argument('--pcm-gain', type=float, default=None, help='PCM grip gain; default from profile pcm_grip_gain, else 0.3')
    parser.add_argument('--moonlight-rumble-socket', type=Path, default=None, help='Receive Moonlight native rumble for DSP mixing')
    parser.add_argument('--pcm-forwarded', action='store_true', help='Receive packets validated and forwarded by the observer')
    parser.add_argument('--pcm-wait', type=float, default=300.0)
    parser.add_argument('--trigger-preset', type=Path)
    parser.add_argument('--auto-gain', type=Path)
    parser.add_argument('--duty-guard', action='store_true', default=None)
    parser.add_argument('--voice-vad', action='store_true', default=None)
    parser.add_argument('--owner-fd', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--session-id', help=argparse.SUPPRESS)
    parser.add_argument('--profile-revision', help=argparse.SUPPRESS)
    parser.add_argument('--lifecycle-fd', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.pcm_continuous and args.grip_source != 'pcm':
        parser.error('--pcm-continuous requires --grip-source pcm')
    for name in ('gap', 'max_wait', 'settle'):
        if not math.isfinite(getattr(args, name)) or getattr(args, name) < 0:
            parser.error(name + ' must be finite and non-negative')
    if args.moonlight_rumble_socket is not None and args.grip_source != 'dsp':
        parser.error('--moonlight-rumble-socket requires DSP mode')
    if args.cycles < 0:
        parser.error('cycles must be non-negative')
    if args.keep_cycles < 0:
        parser.error('keep-cycles must be non-negative')
    if args.run and not args.rumble_off:
        parser.error('--run requires --rumble-off after disabling Moonlight native rumble')
    if args.session_id is not None and not SESSION_ID.fullmatch(args.session_id):
        parser.error('invalid supervisor session ID')
    try:
        configuration = Configuration(resolve(args.profile), lambda p: effective_profile(p, args), resolve)
        if configuration.effective.get('native_rumble_mode', 'off') == 'overlay' and not args.native_rumble_virtual_only:
            raise ValueError('Native overlay requires --native-rumble-virtual-only confirmation')
        if args.profile_revision is not None and configuration.files[str(configuration.path)] != args.profile_revision:
            raise ValueError('UI 选中的配置版本已改变，请重新载入后启动')
        if getattr(args, 'grip_source', 'dsp') == 'pcm':
            if args.pcm_socket is None:
                parser.error('--grip-source pcm requires --pcm-socket (the observer forward path)')
            build_pcm_command(configuration.effective, args.run, args.rumble_off, args.seconds,
                              pcm_socket=args.pcm_socket, pcm_gain=pcm_gain_value(configuration.effective, args), pcm_wait=args.pcm_wait,
                                                pcm_direct=not getattr(args, 'pcm_forwarded', False))
        else:
            build_command(configuration.effective, validation_nodes(configuration.effective), args.run, args.rumble_off, args.seconds)
        session_id = args.session_id or identifier('supervisor')
        with output_lease(args.run, args.owner_fd, role='supervisor', session_id=session_id) as owner_fd:
            record = SessionRecord(ROOT / 'evidence', session_id, configuration, vars(args) | {'profile': str(resolve(args.profile)),
                                   'grip_preset': str(args.grip_preset) if args.grip_preset else None,
                                   'trigger_preset': str(args.trigger_preset) if args.trigger_preset else None,
                                   'auto_gain': str(args.auto_gain) if args.auto_gain else None,
                           'pcm_socket': str(args.pcm_socket) if args.pcm_socket else None,
                           'moonlight_rumble_socket': str(args.moonlight_rumble_socket) if args.moonlight_rumble_socket else None})
            print(f'SUPERVISOR_SESSION {record.path}', flush=True)
            worker = Supervisor(args, configuration, record, owner_fd)
            old = {sig: signal.signal(sig, worker.stop) for sig in (signal.SIGINT, signal.SIGTERM)}
            lifecycle = None
            reason, returncode = 'supervisor_error', 1
            try:
                if args.lifecycle_fd is not None:
                    lifecycle = ParentLifecycle(args.lifecycle_fd, worker.stop)
                    lifecycle.start()
                reason, returncode = worker.run()
            except Exception as exc:
                record.event('supervisor_error', error=str(exc))
            finally:
                try:
                    record.finish(reason, returncode)
                finally:
                    if lifecycle is not None:
                        lifecycle.close()
                    for sig, handler in old.items():
                        signal.signal(sig, handler)
            print(f'SUPERVISOR_EXIT {reason} (rc {returncode})', flush=True)
            return returncode
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
