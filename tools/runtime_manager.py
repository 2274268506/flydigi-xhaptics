# SPDX-License-Identifier: GPL-3.0-or-later
"""Own only the supervisor launched by this UI, with an inherited output lease."""
from safety_limits import SAMPLE_CAP
from session_errors import RuntimeConflict
from moonlight_client import MoonlightClient, find_moonlight_clients
from session_progress import session_progress
import json
import os
from pathlib import Path
import secrets
import signal
import shlex
import subprocess
import sys
import threading
import time

from log_rotate import LogRotator
from output_owner import output_lease, owner_busy
from session_record import identifier, atomic_json, cycle_result
from start_moonlight import build_command, build_pcm_command, pcm_gain_from_profile, native_trigger_args, dsp_mix_args
from audio_sources import validation_nodes
import pcm_session_gate as pcm_gate

LOG_MAX_BYTES = 262144
LOG_BACKUPS = 2
PCM_SNAPSHOT_STALE_NS = 3_000_000_000
PCM_PACKET_STALE_NS = 500_000_000


def pcm_live_state(snapshot, session_id, cycle, now_ns=None):
    """Classify fresh host-side evidence; silence is based on last valid packet payload."""
    now_ns = time.monotonic_ns() if now_ns is None else now_ns
    if not isinstance(snapshot, dict) or snapshot.get('session_id') != session_id or snapshot.get('cycle') != cycle:
        return {'state': 'unavailable'}
    sample = snapshot.get('sample_monotonic_ns')
    if type(sample) is not int or not 0 <= now_ns - sample <= PCM_SNAPSHOT_STALE_NS:
        return {'state': 'unavailable'}
    last = snapshot.get('last_accepted_monotonic_ns')
    if last is None:
        state, age_ms = 'waiting', None
    elif type(last) is not int or not 0 <= now_ns - last:
        return {'state': 'unavailable'}
    else:
        age_ms = (now_ns - last) / 1e6
        state = 'interrupted' if now_ns - last > PCM_PACKET_STALE_NS else (
            'receiving_nonzero' if snapshot.get('last_packet_nonzero') is True else
            'receiving_zero' if snapshot.get('last_packet_nonzero') is False else 'receiving')
    return {'state': state, 'last_packet_age_ms': age_ms,
            'source': snapshot.get('source') if snapshot.get('source') in ('waiting', 'pcm', 'rumble') else 'waiting',
            **{key: snapshot.get(key) if type(snapshot.get(key)) is int and snapshot[key] >= 0 else None
               for key in ('accepted', 'rejected', 'nonzero_packets', 'underruns', 'frames', 'rumble_events', 'rumble_fallback_blocks', 'reports_sent', 'nonzero_reports', 'discarded_pairs')},
            'reject_reasons': {str(k): v for k, v in (snapshot.get('reject_reasons') or {}).items()
                               if isinstance(k, str) and type(v) is int and v >= 0} if isinstance(snapshot.get('reject_reasons', {}), dict) else {},
            'scope': 'current cycle host observation, not mechanical output'}


class RuntimeManager:
    def __init__(self, store, lease_path=None):
        self.store = store
        self.root = store.root
        self.lease_path = lease_path
        self.mutex = threading.RLock()
        self.child = None
        self.phase = 'idle'
        self.metadata = {}
        self.closing = False
        self.finished = threading.Event()
        self.finished.set()
        self.result_cache = None
        self.pcm_observer = None
        self.client = MoonlightClient(self.root)

    @property
    def moonlight_client(self):
        return self.client.process

    @moonlight_client.setter
    def moonlight_client(self, value):
        self.client.process = value

    @property
    def moonlight_client_command(self):
        return self.client.command

    @moonlight_client_command.setter
    def moonlight_client_command(self, value):
        self.client.command = value

    def _command(self, profile_id, revision, session_id, owner_fd, lifecycle_fd, pcm_socket=None,
                 profile=None, direct_pcm=False, moonlight_rumble=False):
        command = [sys.executable, str(self.root / 'tools/live_supervisor.py'),
                   '--profile', str(self.store.path(profile_id)), '--seconds', '30', '--cycles', '0',
                   '--run', '--rumble-off', '--owner-fd', str(owner_fd), '--session-id', session_id,
                   '--profile-revision', revision, '--lifecycle-fd', str(lifecycle_fd)]
        if pcm_socket is not None:
            # Only reached after pcm_session_gate has confirmed vibration and a bound socket.
            if moonlight_rumble:
                command += ['--moonlight-rumble-socket', str(pcm_socket)]
            else:
                command += ['--grip-source', 'pcm', '--pcm-socket', str(pcm_socket)]
                command += ['--pcm-continuous']
            command += ['--gap', '0']
        return command

    def _start_pcm_observer(self, pcm_socket, ready_file):
        command = [sys.executable, str(self.root / 'tools/moonlight_observe.py'), '--prepare',
                   '--manifest', str(self.root / 'evidence/moonlight-pcm-continuous-composite-20261210/build.json'),
                   '--pcm-observation', '--continuous-pcm', '--forward-pcm', str(pcm_socket),
                   '--seconds', '3600', '--wait-seconds', '600', '--ready-file', str(ready_file),
                   '--status-file', str(ready_file.parent / 'observer-live.json')]
        with (ready_file.parent / 'observer-error.log').open('wb') as errors:
            return subprocess.Popen(command, cwd=self.root, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=errors, start_new_session=True)

    def _wait_pcm_socket(self, child, pcm_socket, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                pcm_gate.check_socket_ready(pcm_socket)
                return True
            except pcm_gate.PcmGateError:
                if child.poll() is not None:
                    raise RuntimeConflict('PCM consumer exited before binding the prepared socket')
                time.sleep(0.025)
        raise RuntimeConflict('PCM consumer did not bind the prepared socket in time')

    def status(self):
        with self.mutex:
            state = {**self.metadata, 'phase': self.phase, 'active': self.child is not None,
                     'can_stop': self.child is not None, 'closing': self.closing,
                     'policy': 'only this UI child can be stopped; no PID adoption or force kill'}
            clients = find_moonlight_clients(self.root / 'build/moonlight-vrr-compile/app/moonlight',
                                            self.metadata.get('pcm_client_command') if self.child is not None else None)
            state['moonlight_clients'] = clients
            state['observer_enabled'] = bool(self.child is not None and self.metadata.get('observer_enabled'))
            if self.metadata.get('pcm_client_command'):
                state['pcm_client_command'] = self.metadata['pcm_client_command']
            if self.child is not None:
                state['elapsed_seconds'] = max(0, time.monotonic() - self.metadata['started_monotonic'])
                if self.child.poll() is not None:
                    state['phase'] = 'finishing'
                elif self.metadata.get('grip_source') == 'pcm' and self.phase != 'stopping':
                    state['phase'] = 'running'
            elif self.phase == 'idle' or self.phase in ('stopped', 'error'):
                try:
                    if owner_busy(self.lease_path):
                        state.update(phase='external_busy', can_stop=False)
                except (ValueError, OSError) as exc:
                    state.update(phase='unavailable', owner_error=str(exc))
            session_id = self.metadata.get('session_id')
            if session_id:
                try:
                    path = self.root / 'evidence' / session_id / 'summary.json'
                    with path.open('rb') as file:
                        raw = file.read(65537)
                    if len(raw) <= 65536:
                        summary = json.loads(raw)
                        if summary.get('session_id') == session_id:
                            state['session'] = summary
                            state['session_progress'] = session_progress(summary, path.parent, self.metadata.get('pcm_continuous', False))
                            run_id = summary.get('latest_run_id')
                            cycle = summary.get('latest_cycle')
                            cache_key = (session_id, run_id, cycle)
                            if run_id and cycle:
                                if self.result_cache is None or self.result_cache[0] != cache_key:
                                    result = cycle_result(self.root / 'evidence', run_id, session_id, cycle)
                                    if result is not None:
                                        self.result_cache = (cache_key, {key: result.get(key) for key in
                                            ('error', 'error_code', 'error_details', 'stop_reason', 'device_preflight', 'cleanup_errors', 'ram_unchanged')})
                                if self.result_cache and self.result_cache[0] == cache_key:
                                    state['latest_cycle_result'] = self.result_cache[1]
                            if self.child is not None and self.phase != 'stopping' and self.child.poll() is None:
                                state['phase'] = {'waiting_pcm':'waiting_pcm','waiting_stream':'waiting_stream','waiting_device':'waiting_device',
                                    'device_candidate_returned':'settling','child_started':'running','cycle_started':'running',
                                    'pcm_scheduler_retry':'recovering','pcm_scheduler_retry_exhausted':'finishing',
                                    'cycle_finished':'cycle_gap','stop_requested':'stopping','session_finished':'finishing'}.get(summary.get('phase'),self.phase)
                            if self.child is not None and self.metadata.get('grip_source') == 'pcm':
                                try:
                                    with (path.parent / 'pcm-live.json').open('rb') as live:
                                        raw_live = live.read(8193)
                                    if len(raw_live) > 8192:
                                        raise ValueError('PCM snapshot too large')
                                    state['pcm_live'] = pcm_live_state(json.loads(raw_live), session_id, cycle)
                                except (OSError, ValueError, TypeError):
                                    state['pcm_live'] = {'state': 'unavailable'}
                except (OSError, ValueError, AttributeError):
                    pass
            log_path = self.metadata.get('log_path')
            if log_path:
                if self.child is not None and self.pcm_observer is not None:
                    try:
                        with (self.root / log_path).parent.joinpath('observer-live.json').open('rb') as source:
                            raw_observer = source.read(8193)
                        report = json.loads(raw_observer) if len(raw_observer) <= 8192 else None
                        now = time.monotonic_ns()
                        sample = report.get('sample_monotonic_ns') if isinstance(report, dict) else None
                        if type(sample) is int and 0 <= now - sample <= PCM_SNAPSHOT_STALE_NS:
                            last = report.get('last_valid_monotonic_ns')
                            state['pcm_observer'] = {
                                **{key: report.get(key) if type(report.get(key)) is int and report[key] >= 0 else None
                                   for key in ('received', 'forwarded', 'forward_dropped', 'rejected')},
                                'last_valid_age_ms': ((now - last) / 1e6 if type(last) is int and 0 <= last <= now else None),
                                'forward_failures': {key: report.get('forward_failures', {}).get(key)
                                                     for key in ('queue_full', 'consumer_unavailable')
                                                     if isinstance(report.get('forward_failures'), dict)},
                                'phase': report.get('phase'),
                                'remaining_seconds': report.get('remaining_seconds'),
                                'stop_reason': report.get('stop_reason'),
                                'scope': 'observer lifetime; forwarded means queued to consumer socket'}
                    except (OSError, ValueError, TypeError):
                        pass
                try:
                    error_path = (self.root / log_path).parent / 'observer-error.log'
                    with error_path.open('rb') as errors:
                        errors.seek(0, 2)
                        errors.seek(max(0, errors.tell() - 4096))
                        state['observer_error_tail'] = errors.read(4096).decode('utf-8', errors='replace')
                except OSError:
                    pass
                try:
                    with (self.root / log_path).open('rb') as file:
                        file.seek(0, 2)
                        file.seek(max(0, file.tell() - 8192))
                        state['log_tail'] = file.read(8192).decode('utf-8', errors='replace')
                except OSError:
                    pass
            return state

    def start(self, request):
        if not isinstance(request, dict) or request.get('rumble_off') is not True:
            raise ValueError('启动前必须明确确认已关闭 Moonlight / 所选程序的原生手柄震动')
        with self.mutex:
            if self.closing or self.child is not None:
                raise RuntimeConflict('已有本界面的会话或清理尚未完成，不能重复启动')
            profile_id = request.get('id')
            profile, revision = self.store.load(profile_id)
            overlay = profile.get('native_rumble_mode', 'off') == 'overlay'
            if overlay and request.get('native_virtual_only') is not True:
                raise ValueError('原生叠加需要确认游戏只向本项目虚拟手柄发送震动，不直接震动实体手柄')
            if not secrets.compare_digest(str(request.get('expected_revision', '')), revision):
                raise RuntimeConflict('配置版本已改变，请重新载入后启动')
            # Validate files and fixed caps before leasing/launching. No audio
            # metadata lookup, capture or HID is performed by this validation.
            pcm_socket = None
            moonlight_rumble = request.get('moonlight_rumble') is True
            if moonlight_rumble and request.get('grip_source') == 'pcm':
                raise RuntimeConflict('DSP原生震动与PCM模式不能同时启用')
            if request.get('grip_source') == 'pcm':
                # PCM is opt-in and never falls back to DSP: refuse rather than substitute.
                try:
                    pcm_socket = pcm_gate.check_pcm_request(request)
                    pcm_gate.check_forward_directory(pcm_socket, allow_existing=True)
                except pcm_gate.PcmGateError as exc:
                    raise RuntimeConflict(str(exc))
                build_pcm_command(profile, True, True, 30, pcm_socket=pcm_socket,
                                  pcm_gain=pcm_gain_from_profile(profile, 0.3), pcm_wait=300,
                                  pcm_direct=False)
            else:
                build_command(profile, validation_nodes(profile), True, True, 30)
                if moonlight_rumble:
                    pcm_socket = pcm_gate.check_pcm_request(request)
                    pcm_gate.check_forward_directory(pcm_socket, allow_existing=True)
            if moonlight_rumble:
                dsp_mix_args(profile)
                native_trigger_args(profile)  # Validate transfer settings before starting a child.
            session_id = identifier('supervisor')
            lease = output_lease(True, role='ui', session_id=session_id, path=self.lease_path)
            owner_fd = lease.__enter__()
            directory = None
            read_fd = write_fd = log_read_fd = log_write_fd = child = pump = rotator = None
            try:
                if pcm_socket is not None:
                    pcm_gate.remove_stale_socket(pcm_socket)
                directory = self.root / 'evidence' / identifier('ui-runtime')
                directory.mkdir(parents=True, exist_ok=False)
                atomic_json(directory / 'request.json', {'session_id': session_id, 'profile_id': profile_id,
                            'profile_revision': revision, 'profile_name': profile['name'],
                            'rumble_off_asserted': True, 'native_virtual_only_asserted': overlay,
                            'seconds_per_cycle': None if pcm_socket is not None and not moonlight_rumble else 30,
                            'statistics_interval_seconds': 30, 'sample_cap': SAMPLE_CAP})
                rotator = LogRotator(directory / 'supervisor.log', LOG_MAX_BYTES, LOG_BACKUPS)
                log_read_fd, log_write_fd = os.pipe2(os.O_CLOEXEC)
                read_fd, write_fd = os.pipe2(os.O_CLOEXEC)
                if pcm_socket is None:
                    command = self._command(profile_id, revision, session_id, owner_fd, read_fd)
                else:
                    command = self._command(profile_id, revision, session_id, owner_fd, read_fd, pcm_socket, moonlight_rumble=True) if moonlight_rumble else self._command(profile_id, revision, session_id, owner_fd, read_fd, pcm_socket)
                if overlay:
                    command.append('--native-rumble-virtual-only')
                child = subprocess.Popen(command, stdout=log_write_fd, stderr=subprocess.STDOUT,
                                         pass_fds=(owner_fd, read_fd), start_new_session=True)
                pump = threading.Thread(target=self._pump, args=(log_read_fd, rotator), daemon=True)
                pump.start()
                log_read_fd = None  # owned by the pump thread until EOF
                if pcm_socket is not None:
                    self._wait_pcm_socket(child, pcm_socket)
                os.close(read_fd)
                read_fd = None
                os.close(log_write_fd)
                log_write_fd = None
                self.child = child
                self.phase = 'starting'
                self.metadata = {'session_id': session_id, 'profile_id': profile_id, 'profile_name': profile['name'],
                                 'native_rumble_mode': profile.get('native_rumble_mode', 'off'),
                                 'grip_source': 'pcm' if pcm_socket is not None and not moonlight_rumble else 'dsp',
                                 'pcm_continuous': pcm_socket is not None and not moonlight_rumble,
                                 'moonlight_rumble': moonlight_rumble,
                                 'profile_revision': revision, 'pid': child.pid,
                                 'started_monotonic': time.monotonic(),
                                 'log_path': str((directory / 'supervisor.log').relative_to(self.root))}
                self.finished.clear()
                if pcm_socket is not None:
                    from moonlight_observe import client_command
                    client_cmd = client_command(self.root / 'build/moonlight-vrr-compile/app/moonlight',
                                                pcm_socket, 0, pcm=not moonlight_rumble, continuous=not moonlight_rumble)
                    self.metadata['pcm_client_command'] = __import__('shlex').join(client_cmd)
                    self.phase = 'running'
                watcher = threading.Thread(target=self._watch, args=(child, lease, rotator, pump, write_fd), daemon=True)
                watcher.start()
            except BaseException as exc:
                if self.pcm_observer is not None and self.pcm_observer.poll() is None:
                    self.pcm_observer.send_signal(signal.SIGTERM)
                    self.pcm_observer.wait(timeout=3)
                self.pcm_observer = None
                if child is not None:
                    if child.poll() is None:
                        child.send_signal(signal.SIGTERM)
                    child.wait()  # Preserve cleanup; never force kill output.
                for fd in (read_fd, write_fd, log_read_fd, log_write_fd):
                    if fd is not None:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                if pump is not None:
                    pump.join(timeout=1)
                    if not pump.is_alive() and rotator is not None:
                        rotator.close()
                elif rotator is not None:
                    rotator.close()
                lease.__exit__(None, None, None)
                self.child = None
                self.phase = 'error'
                self.metadata = {'launch_error': str(exc), 'attempted_profile_id': profile_id,
                                 'attempted_profile_name': profile['name'],
                                 'log_path': str((directory / 'supervisor.log').relative_to(self.root)) if directory is not None else None}
                self.finished.set()
                raise
            return self.status()

    def _pump(self, read_fd, rotator):
        try:
            while True:
                try:
                    data = os.read(read_fd, 65536)
                except OSError:
                    break
                if not data:
                    break
                rotator.write(data)
        finally:
            try:
                os.close(read_fd)
            except OSError:
                pass
            rotator.close()

    def _watch(self, child, lease, rotator, pump, write_fd):
        observer_failure = False
        while child.poll() is None:
            observer = self.pcm_observer
            if observer is not None and observer.poll() is not None:
                with self.mutex:
                    if self.phase != 'stopping':
                        observer_failure = True
                        self.metadata['observer_returncode'] = observer.returncode
                        try:
                            status_path = (self.root / self.metadata['log_path']).parent / 'observer-live.json'
                            with status_path.open('rb') as source:
                                raw_status = source.read(8193)
                            final_status = json.loads(raw_status) if len(raw_status) <= 8192 else {}
                            reason = final_status.get('stop_reason')
                            if reason in ('waiting_timeout', 'duration_limit', 'interrupted'):
                                self.metadata['observer_stop_reason'] = reason
                        except (OSError, ValueError, KeyError, TypeError, AttributeError):
                            pass
                        self.metadata['manager_error'] = 'PCM forwarder exited (code %s); output session stopped' % observer.returncode
                        self.phase = 'stopping'
                        self.metadata.pop('pcm_client_command', None)
                        try:
                            child.send_signal(signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                break
            time.sleep(0.025)
        returncode = child.wait()
        observer = self.pcm_observer
        if observer is not None:
            if observer.poll() is None:
                try:
                    observer.send_signal(signal.SIGTERM)
                except ProcessLookupError:
                    pass
            try:
                observer.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.metadata['observer_cleanup_error'] = 'PCM forwarder did not exit after SIGTERM'
                observer.wait()
            self.pcm_observer = None
        pump.join(timeout=5)
        if not pump.is_alive():
            rotator.close()
        with self.mutex:
            cleanup_error = None
            try:
                try:
                    os.close(write_fd)
                finally:
                    lease.__exit__(None, None, None)
            except Exception as exc:
                cleanup_error = str(exc)
            finally:
                self.metadata['returncode'] = returncode
                if cleanup_error:
                    self.metadata['manager_error'] = cleanup_error
                self.metadata.pop('pcm_client_command', None)
                self.phase = 'stopped' if returncode == 0 and not cleanup_error and not observer_failure else 'error'
                self.child = None
                self.finished.set()

    def open_moonlight(self, request):
        with self.mutex:
            if not isinstance(request, dict):
                raise RuntimeConflict('请求格式无效')
            command = None
            if self.child is not None and self.child.poll() is None and self.phase != 'stopping':
                if request.get('session_id') != self.metadata.get('session_id'):
                    raise RuntimeConflict('会话已改变，请刷新后重试')
                command = self.metadata.get('pcm_client_command')
            if request.get('feedback_required') is True and not command:
                raise RuntimeConflict('请先启动游玩连接，再打开 Moonlight')
            if not command:
                command = shlex.join(['env',
                    'XDG_CONFIG_HOME=' + str(Path.home() / '.config/moonlight-vrr'),
                    'XDG_CACHE_HOME=' + str(Path.home() / '.cache/moonlight-vrr'),
                    str(self.root / 'build/moonlight-vrr-compile/app/moonlight')])
            log_directory = (self.root / self.metadata['log_path']).parent if self.metadata.get('log_path') else self.root / 'evidence'
            return self.client.open(command, log_directory)

    def set_observer(self, request):
        with self.mutex:
            if not isinstance(request, dict) or type(request.get('enabled')) is not bool:
                raise RuntimeConflict('观察者开关请求无效')
            if self.child is None or self.child.poll() is not None or self.metadata.get('grip_source') != 'pcm':
                raise RuntimeConflict('请先启动 PCM 游玩会话')
            if request.get('session_id') != self.metadata.get('session_id'):
                raise RuntimeConflict('会话已改变，请刷新后重试')
            path = self.root / 'evidence' / self.metadata['session_id'] / 'observer-enabled'
            if request['enabled']:
                path.touch(mode=0o600, exist_ok=True)
            else:
                path.unlink(missing_ok=True)
            self.metadata['observer_enabled'] = request['enabled']
            return self.status()

    def stop(self, request):
        with self.mutex:
            if not isinstance(request, dict) or request.get('session_id') != self.metadata.get('session_id') or not self.metadata.get('session_id'):
                raise RuntimeConflict('停止请求与当前会话不匹配，请刷新运行状态')
            if self.child is not None:
                self.phase = 'stopping'
                if self.pcm_observer is not None and self.pcm_observer.poll() is None:
                    try:
                        self.pcm_observer.send_signal(signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                if self.child.poll() is None:
                    try:
                        self.child.send_signal(signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            return self.status()

    def close(self):
        with self.mutex:
            self.closing = True
            if self.child is not None:
                self.stop({'session_id': self.metadata['session_id']})
        self.finished.wait()  # Explicitly wait for our owner and lease cleanup.
