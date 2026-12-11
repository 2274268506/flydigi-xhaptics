# SPDX-License-Identifier: GPL-3.0-or-later
"""Exact cycle attribution and append-only supervisor audit, without hardware."""
import datetime
import hashlib
import heapq
import json
import math
import os
from pathlib import Path
import re
import secrets
import tempfile
import time

SESSION_ID = re.compile(r'supervisor-\d{8}T\d{6}\.\d{6}Z-[0-9a-f]{12}\Z')
RUN_ID = re.compile(r'live-grip-\d{8}T\d{6}\.\d{6}Z-[0-9a-f]{12}\Z')
MAX_EVENTS_BYTES = 4 * 1024 * 1024


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def identifier(prefix):
    return prefix + '-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ') + '-' + secrets.token_hex(6)


def validate_tags(run_id, session_id, cycle):
    if run_id is None and session_id is None and cycle is None:
        return
    if (not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id)
            or not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id)
            or isinstance(cycle, bool) or not isinstance(cycle, int) or cycle < 1):
        raise ValueError('监督会话、轮次与运行 ID 必须完整且有效')


def atomic_json(path, value):
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.session-', delete=False, mode='w') as file:
            temporary = Path(file.name)
            json.dump(value, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write('\n')
            file.flush()
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def fingerprint(path):
    with Path(path).open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


class Configuration:
    def __init__(self, path, effective_profile, resolve):
        self.path = Path(path).resolve()
        self.raw = self.path.read_bytes()
        self.profile = json.loads(self.raw)
        if not isinstance(self.profile, dict):
            raise ValueError('Profile must be an object')
        self.effective = effective_profile(self.profile)
        self.files = {str(self.path): hashlib.sha256(self.raw).hexdigest()}
        keys = ['preset', 'auto_gain', 'baseline']
        if self.effective.get('trigger_output'):
            keys.append('trigger_preset')
        for key in keys:
            resource = resolve(self.effective[key]).resolve()
            self.files[str(resource)] = fingerprint(resource)
        if self.effective.get('native_rumble_mode', 'off') == 'overlay':
            helper = resolve('tools/native_proxy.py').resolve()
            self.files[str(helper)] = fingerprint(helper)

    def check(self):
        for path, digest in self.files.items():
            try:
                unchanged = fingerprint(path) == digest
            except OSError:
                unchanged = False
            if not unchanged:
                raise ValueError('配置或资源已改变：' + path)


def cycle_result(root, run_id, session_id, cycle):
    validate_tags(run_id, session_id, cycle)
    path = Path(root) / run_id / 'result.json'
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError('拒绝读取符号链接轮次结果')
    try:
        with path.open('rb') as file:
            raw = file.read(8 * 1024 * 1024 + 1)
    except FileNotFoundError:
        return None
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError('轮次结果超过读取上限')
    result = json.loads(raw)
    if (not isinstance(result, dict) or result.get('run_id') != run_id
            or result.get('supervisor_session_id') != session_id or type(result.get('supervisor_cycle')) is not int
            or result.get('supervisor_cycle') != cycle):
        raise ValueError('轮次结果不属于当前监督会话；拒绝归属其他运行记录')
    return result


def finite(value):
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value) and value >= 0)


class SessionRecord:
    def __init__(self, evidence_root, session_id, configuration, options):
        self.evidence_root = Path(evidence_root)
        self.path = self.evidence_root / session_id
        self.path.mkdir(parents=True, exist_ok=False)
        self.started = time.monotonic_ns()
        self.sequence = 0
        self.previous_end = None
        self.run_ids = []
        self.stripped = set()
        self.events_size = 0
        manifest = {'schema': 1, 'kind': 'supervisor-session', 'id': session_id,
                    'pid': os.getpid(), 'started_at_utc': utc(), 'started_monotonic_ns': self.started,
                    'profile_path': str(configuration.path), 'file_sha256': configuration.files,
                    'profile': configuration.profile, 'effective_profile': configuration.effective,
                    'options': options, 'limits': 'host timestamps; no mechanical latency, subjective or long-duration acceptance inferred'}
        try:
            manifest['boot_id'] = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        except OSError:
            manifest['boot_id'] = None
        atomic_json(self.path / 'manifest.json', manifest)
        self.summary = {'schema': 1, 'session_id': session_id, 'status': 'recording',
                        'cycles_started': 0, 'cycles_recorded': 0, 'cycles_failed': 0,
                        'cycles_missing_result': 0, 'timing_warnings': 0,
                        'stream_loop_ms_sum': 0.0, 'max_stream_gap_ms': None,
                        'stream_gap_samples': 0, 'latest_result': None,
                        'child_cpu_s_sum': 0.0, 'max_child_rss_kb': None,
                        'last_child_cpu_s': None, 'last_child_rss_kb': None,
                        'scope': 'one supervisor invocation; recording status alone does not prove process is alive or motors are active'}
        self.event('session_started')

    def event(self, name, **fields):
        self.sequence += 1
        event = {'sequence': self.sequence, 'event': name, 'utc': utc(), 'monotonic_ns': time.monotonic_ns(), **fields}
        # This is outside the physical output loop. No trace/audio is copied.
        line = json.dumps(event, ensure_ascii=False, allow_nan=False) + '\n'
        encoded = len(line.encode('utf-8'))
        if self.events_size and self.events_size + encoded > MAX_EVENTS_BYTES:
            os.replace(self.path / 'events.jsonl', self.path / 'events.jsonl.1')
            self.events_size = 0
        with (self.path / 'events.jsonl').open('a') as file:
            file.write(line)
            file.flush()
        self.events_size += encoded
        self.summary.update(updated_at_utc=event['utc'], wall_elapsed_ms=(event['monotonic_ns'] - self.started) / 1e6)
        self.summary['phase'] = name
        atomic_json(self.path / 'summary.json', self.summary)

    def pcm_queue_drained(self, cycle, report):
        """Counts intentional round-boundary discards, not transport loss or PCM samples."""
        count = report['discarded_datagrams']
        self.summary['pcm_boundary_discarded_datagrams'] = self.summary.get('pcm_boundary_discarded_datagrams', 0) + count
        self.summary['pcm_boundary_drain_limit_hits'] = self.summary.get('pcm_boundary_drain_limit_hits', 0) + int(report['limit_reached'])
        self.summary['pcm_boundary_latest'] = dict(report)
        self.event('pcm_queue_drained', cycle=cycle, **report,
                   scope='intentional bounded queue discard before round; not lost packets or mechanical silence')

    def cycle_started(self, cycle, run_id, argv):
        self.summary['cycles_started'] += 1
        self.summary.update(latest_cycle=cycle, latest_run_id=run_id)
        self.run_ids.append(run_id)
        self.event('cycle_started', cycle=cycle, run_id=run_id, argv=argv)

    def cycle_finished(self, cycle, run_id, returncode, result, decision, resources=None):
        if result is not None:
            self.summary['cycles_recorded'] += 1
            self.summary['latest_result'] = run_id + '/result.json'
            elapsed = result.get('elapsed_ms')
            if finite(elapsed):
                self.summary['stream_loop_ms_sum'] += elapsed
        else:
            self.summary['cycles_missing_result'] += 1
        if decision not in ('continue', 'signal'):
            self.summary['cycles_failed'] += 1
        if resources:
            cpu = resources.get('child_cpu_total_s')
            rss = resources.get('max_tree_rss_kb')
            self.summary['last_child_cpu_s'] = cpu
            self.summary['last_child_rss_kb'] = rss
            if finite(cpu):
                self.summary['child_cpu_s_sum'] = round(self.summary.get('child_cpu_s_sum', 0.0) + cpu, 4)
            if finite(rss):
                prior = self.summary.get('max_child_rss_kb')
                self.summary['max_child_rss_kb'] = max(prior if prior is not None else rss, rss)
        compact = ({key: result.get(key) for key in (
            'stop_reason', 'error', 'cleanup_errors', 'ram_unchanged', 'reports_sent', 'nonzero_reports',
            'max_host_lateness_ms', 'write_latency', 'queue', 'trigger_queue', 'hid_write',
            'cleanup_unavailable_device_lost')}
                   if result is not None else None)
        gap = None
        if result is not None:
            start, end = result.get('stream_start_monotonic_ns'), result.get('stream_end_monotonic_ns')
            if finite(start) and finite(end) and end >= start:
                if self.previous_end is not None and start >= self.previous_end:
                    gap = (start - self.previous_end) / 1e6
                    self.summary['stream_gap_samples'] += 1
                    prior = self.summary['max_stream_gap_ms']
                    self.summary['max_stream_gap_ms'] = max(prior if prior is not None else gap, gap)
                elif self.previous_end is not None:
                    self.summary['timing_warnings'] += 1
                self.previous_end = end
            else:
                self.summary['timing_warnings'] += 1
                self.previous_end = None
        else:
            self.previous_end = None
        self.event('cycle_finished', cycle=cycle, run_id=run_id, returncode=returncode,
                   decision=decision, result=compact, stream_gap_ms=gap, resources=resources,
                   gap_scope='between stream loops of linked cycles; includes cleanup/retry/startup, not mechanical silence')

    def _strip_trace(self, run_id):
        path = self.evidence_root / run_id
        result_file = path / 'result.json'
        if path.is_symlink() or result_file.is_symlink() or not result_file.is_file():
            return False
        with result_file.open('rb') as file:
            raw = file.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            return False
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get('run_id') != run_id:
            return False
        changed = False
        if data.get('trace'):
            data['trace'] = []
            data['trace_stripped'] = True
            data['trace_stripped_reason'] = 'cycle retention: per-write trace removed, metrics kept'
            atomic_json(result_file, data)
            changed = True
        log = path / 'renderer.log'
        if log.is_file() and not log.is_symlink():
            log.unlink()
        return changed

    def prune_cycles(self, keep):
        """Strip the per-write trace from cycles older than the newest ``keep``.

        Called with ``keep <= 0`` (disabled) by default so raw evidence is kept.
        The metrics in each ``result.json`` stay; only the large trace and the
        shared renderer log are removed, keeping disk growth bounded in long
        continuous sessions.
        """
        if isinstance(keep, bool) or not isinstance(keep, int) or keep <= 0:
            return []
        cutoff = max(0, len(self.run_ids) - keep)
        touched = []
        for run_id in self.run_ids[:cutoff]:
            if run_id in self.stripped:
                continue
            try:
                if self._strip_trace(run_id):
                    touched.append(run_id)
            except (OSError, ValueError):
                continue
            self.stripped.add(run_id)
        return touched

    def finish(self, reason, returncode):
        self.summary.update(status='stopped' if returncode == 0 else 'error', exit_reason=reason, returncode=returncode)
        self.event('session_finished', reason=reason, returncode=returncode)


def recent_sessions(evidence_root, limit=8):
    """Read only small atomic summaries; never infer liveness from a stale PID."""
    records, warnings = [], []
    directories = heapq.nlargest(16, (p for p in Path(evidence_root).glob('supervisor-*')
                                      if p.is_dir() and not p.is_symlink() and SESSION_ID.fullmatch(p.name)), key=lambda p: p.name)
    for directory in directories:
        if len(records) >= limit:
            break
        try:
            values = []
            for name in ('manifest.json', 'summary.json'):
                path = directory / name
                if path.is_symlink():
                    raise ValueError('会话文件不能是符号链接')
                with path.open('rb') as file:
                    raw = file.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError('会话摘要超过读取上限')
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError('会话摘要格式不符')
                values.append(value)
            manifest, summary = values
            if manifest.get('id') != directory.name or summary.get('session_id') != directory.name:
                raise ValueError('会话 ID 与目录不符')
            records.append({'id': directory.name, 'summary': summary,
                            'profile_path': manifest.get('profile_path'),
                            'profile_name': manifest.get('profile', {}).get('name'),
                            'hardware_requested': manifest.get('options', {}).get('run') is True,
                            'started_at_utc': manifest.get('started_at_utc'),
                            'liveness_verified': False})
        except (OSError, ValueError, AttributeError) as exc:
            warnings.append({'id': directory.name, 'message': '会话摘要不可读：' + str(exc)})
    return {'records': records, 'warnings': warnings,
            'scope': 'journal records only; no PID probing, no motor/subjective acceptance'}
