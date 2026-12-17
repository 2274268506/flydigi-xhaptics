#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Loopback profile editor and explicit, confirmed supervisor start/stop UI."""
from safety_limits import SAMPLE_CAP
from pcm_parameters import NUMERIC_OPTIONS
from dsp_content import read_mode
from dsp_mix_policy import from_profile as dsp_policy_from_profile
from trigger_policy import independent_dsp_profile
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import shlex
import subprocess
import tempfile
import threading
from urllib.parse import urlsplit
import webbrowser
import errno

from start_moonlight import ROOT, build_command, resolve
from start_moonlight import playback_nodes
from controller_selection import candidates
from run_diagnostics import recent_runs
from runtime_manager import RuntimeManager, RuntimeConflict
from output_owner import OutputBusy
from audio_sources import audio_nodes, source_settings, validation_nodes
from baseline_manager import BaselineManager, BaselineConflict
from settings_service import ServiceRegistry, code_revision, desktop_shortcut
from pcm_record_web import PcmRecordController
from pcm_session_gate import SessionGrant
from direct_lifecycle import DirectLifecycle, IDLE, PREPARED, CONSUMER_READY, RUNNING, STOPPING
import direct_preflight
import pcm_session_gate as pcm_gate

EDITABLE = {'name', 'preset', 'auto_gain', 'gain', 'default_seconds', 'grip_output', 'trigger_output',
            'trigger_preset', 'trigger_gain', 'trigger_mode', 'pressure_linked',
            'duty_guard', 'voice_vad', 'audio_source_mode', 'playback_application_name',
            'audio_node_name', 'audio_target_serial', 'native_rumble_mode', 'native_rumble_gain', 'peak_shaping',
            'voice_filter_profile'}
AUDIO_FIELDS = {'audio_source_mode', 'playback_application_name', 'audio_node_name', 'audio_target_serial'}
NATIVE_FIELDS = {'native_rumble_mode', 'native_rumble_gain'}
BOOLEAN_FIELDS = ('grip_output', 'trigger_output', 'pressure_linked', 'duty_guard', 'voice_vad')
# PCM trigger keys are optional: absent from a request means "leave the profile value as is".
OPTIONAL_PCM_FIELDS = {'pcm_rumble_trigger_multiplier', 'pcm_rumble_fallback', 'pcm_grip_gain', 'pcm_grip_boost', 'pcm_trigger', 'pcm_trigger_gain', 'pcm_trigger_mode', 'pcm_trigger_motor',
                       'pcm_trigger_motor_release_ms', 'pcm_trigger_motor_pulse_ms'}
OPTIONAL_PCM_FIELDS |= {'dsp_content_mode', 'dsp_mix_policy', 'dsp_rumble_trigger', 'dsp_rumble_trigger_gain', 'dsp_rumble_trigger_multiplier',
                        'dsp_rumble_trigger_mode', 'dsp_rumble_trigger_motor',
                        'dsp_rumble_trigger_motor_release_ms', 'dsp_rumble_trigger_motor_pulse_ms'}
from trigger_policy import PCM_TRIGGER_MODES, PCM_TRIGGER_MOTORS
INCOMPATIBLE = {'v1-x-grip-textured-pulse-v2', 'v2-x-grip-wide-dynamic-v1.07'}
SLUG = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}\Z')
PROFILE_ID = re.compile(r'(?:user/)?[a-zA-Z0-9_-]+\.json\Z')


class Conflict(ValueError):
    pass


def validate_pcm_trigger_values(values):
    """Check only the PCM trigger keys that are present; absent keys are not an error."""
    for key, option in NUMERIC_OPTIONS.items():
        if key in values:
            option.validate(values[key])
    if 'pcm_rumble_fallback' in values and not isinstance(values['pcm_rumble_fallback'], bool):
        raise ValueError('pcm_rumble_fallback 必须是开关')
    if 'pcm_trigger' in values and not isinstance(values['pcm_trigger'], bool):
        raise ValueError('pcm_trigger 必须是开关')
    if 'pcm_trigger_mode' in values and values['pcm_trigger_mode'] not in PCM_TRIGGER_MODES:
        raise ValueError('pcm_trigger_mode 只能是 linear 或 auto')
    if 'pcm_trigger_motor' in values and values['pcm_trigger_motor'] not in PCM_TRIGGER_MOTORS:
        raise ValueError('pcm_trigger_motor 只能是 off、hold 或 pulse')
    for key in ('pcm_trigger_motor_release_ms', 'pcm_trigger_motor_pulse_ms'):
        if key in values:
            value = values[key]
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) \
                    or not 0 <= value <= 1000:
                raise ValueError(key + ' 必须在 0–1000 毫秒之间')
    if 'dsp_rumble_trigger' in values and not isinstance(values['dsp_rumble_trigger'], bool):
        raise ValueError('dsp_rumble_trigger 必须是开关')
    if 'dsp_rumble_trigger_mode' in values and values['dsp_rumble_trigger_mode'] not in PCM_TRIGGER_MODES:
        raise ValueError('dsp_rumble_trigger_mode 只能是 linear 或 auto')
    if 'dsp_rumble_trigger_motor' in values and values['dsp_rumble_trigger_motor'] not in PCM_TRIGGER_MOTORS:
        raise ValueError('dsp_rumble_trigger_motor 只能是 off、hold 或 pulse')
    for key in ('dsp_rumble_trigger_motor_release_ms', 'dsp_rumble_trigger_motor_pulse_ms'):
        if key in values:
            value = values[key]
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or not 0 <= value <= 1000:
                raise ValueError(key + ' 必须在 0–1000 毫秒之间')
    if values.get('dsp_rumble_trigger_mode', 'linear') == 'auto' and values.get('dsp_rumble_trigger_motor', 'off') != 'off':
        raise ValueError('DSP 自动模式与马达模式互斥')
    mode = values.get('pcm_trigger_mode', 'linear')
    motor = values.get('pcm_trigger_motor', 'off')
    if mode == 'auto' and motor != 'off':
        raise ValueError('pcm_trigger_mode auto 与 pcm_trigger_motor 互斥')


class ProfileStore:
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()
        self.profiles = self.root / 'profiles'
        self.custom = self.profiles / 'user'

    def path(self, profile_id):
        if not isinstance(profile_id, str) or not PROFILE_ID.fullmatch(profile_id):
            raise ValueError('配置路径无效')
        path = self.profiles / profile_id
        if path.is_symlink() or path.resolve().parent not in (self.profiles.resolve(), self.custom.absolute()):
            raise ValueError('配置必须是 profiles 下的普通文件')
        return path

    def load(self, profile_id):
        path = self.path(profile_id)
        raw = path.read_bytes()
        profile = json.loads(raw)
        if not isinstance(profile, dict):
            raise ValueError('配置必须是 JSON 对象')
        return profile, hashlib.sha256(raw).hexdigest()

    def commands(self, profile_id):
        native_args = (['--native-rumble-virtual-only']
                       if self.load(profile_id)[0].get('native_rumble_mode') == 'overlay' else [])
        base = ['python3', str(self.root / 'tools/start_moonlight.py'),
                '--profile', str(self.path(profile_id))]
        continuous = ['python3', str(self.root / 'tools/live_supervisor.py'),
                      '--profile', str(self.path(profile_id)), '--seconds', '30', '--cycles', '0',
                      '--run', '--rumble-off']
        return {'inspect_command': shlex.join(base + ['--print-command']),
                'test_command': shlex.join(base + ['--run', '--rumble-off'] + native_args),
                'launch_command': shlex.join(continuous + native_args)}

    def state(self):
        records, errors = [], []
        for pattern in ('*.json', 'user/*.json'):
            for path in sorted(self.profiles.glob(pattern)):
                profile_id = path.relative_to(self.profiles).as_posix()
                try:
                    profile, revision = self.load(profile_id)
                    records.append({'id': profile_id, 'profile': profile, 'revision': revision,
                                    'writable': profile_id.startswith('user/'), **self.commands(profile_id)})
                except (OSError, ValueError) as exc:
                    errors.append({'id': profile_id, 'error': str(exc)})
        catalog = {}
        for key in ('preset', 'auto_gain', 'trigger_preset'):
            paths = set()
            for item in records:
                value = item['profile'].get(key)
                if isinstance(value, str):
                    source = resolve(value)
                    paths.add(source)
                    if source.parent.is_dir():
                        paths.update(source.parent.glob('*.json'))
            catalog[key] = [{'path': str(p), 'name': p.stem, 'available': p.is_file(),
                             'supported': p.stem not in INCOMPATIBLE,
                             'reason': '渲染器不支持此 HPSS band 格式' if p.stem in INCOMPATIBLE else
                                       ('' if p.is_file() else '资源未挂载或文件不存在')}
                            for p in sorted(paths)]
        return {'profiles': records, 'catalog': catalog, 'errors': errors,
                'pcm_parameters': {key: option.public_schema() for key, option in NUMERIC_OPTIONS.items()},
                'policy': {'automatic_capture': False, 'automatic_hardware_output': False,
                           'runtime_control_available': True, 'start_requires_confirmation': True,
                           'sample_cap': SAMPLE_CAP, 'max_seconds': 30}}

    def diagnostics(self):
        history = recent_runs(self.root)
        try:
            streams = [node for node in playback_nodes() if node.get('app') == 'Moonlight']
            playback = {'state': 'unique' if len(streams) == 1 else 'absent' if not streams else 'ambiguous',
                        'nodes': streams, 'error': None}
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            playback = {'state': 'unavailable', 'nodes': [], 'error': str(exc)}
        try:
            device = {'candidates': candidates(), 'identity_queried': False, 'error': None}
        except OSError as exc:
            device = {'candidates': [], 'identity_queried': False, 'error': str(exc)}
        return {**history, 'current_metadata': {'playback': playback, 'device': device},
                'policy': 'reads saved evidence, PipeWire node metadata and sysfs only; no audio capture or HID open'}

    def validate(self, request):
        if not isinstance(request, dict):
            raise ValueError('请求必须是 JSON 对象')
        base, _ = self.load(request.get('base'))
        values = request.get('values')
        if (not isinstance(values, dict) or not (EDITABLE - AUDIO_FIELDS - NATIVE_FIELDS - {'peak_shaping', 'voice_filter_profile'}) <= set(values)
                or set(values) - EDITABLE - OPTIONAL_PCM_FIELDS):
            raise ValueError('设置字段不完整或包含不支持的字段')
        validate_pcm_trigger_values(values)
        dsp_policy_from_profile(values)
        if not isinstance(values['name'], str) or not 1 <= len(values['name'].strip()) <= 100:
            raise ValueError('配置名称须为 1–100 个字符')
        if any(ord(c) < 32 for c in values['name']):
            raise ValueError('配置名称不能包含控制字符')
        for field in BOOLEAN_FIELDS:
            if not isinstance(values[field], bool):
                raise ValueError(field + ' 必须是开关')
        for field in ('gain', 'trigger_gain'):
            value = values[field]
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or not 0.01 <= value <= 1:
                raise ValueError(field + ' 必须在 0.01–1 之间')
        seconds = values['default_seconds']
        if isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= 30:
            raise ValueError('单次时长必须是 1–30 秒的整数')
        if values['trigger_mode'] not in ('auto', 'both', 'stereo', 'left', 'right'):
            raise ValueError('不支持的扳机路由')
        catalogs = self.state()['catalog']
        for field in ('preset', 'auto_gain', 'trigger_preset'):
            value = values[field]
            options = [item for item in catalogs[field] if item['path'] == value]
            if field == 'trigger_preset' and not values['trigger_output'] and not value:
                continue
            if not options or not options[0]['available'] or not options[0]['supported']:
                raise ValueError(field + ' 资源不可用或格式尚不支持')
        profile = dict(independent_dsp_profile(base), **values)
        # Accepted from older clients, but no longer an active output setting.
        profile.pop('dsp_rumble_trigger_gain', None)
        read_mode(profile)
        dsp_policy_from_profile(profile)
        source_settings(profile)
        # Original records may have narrower acceptance. Custom settings do not
        # inherit an assertion of hardware or subjective acceptance.
        profile.update(name=values['name'].strip(), sample_cap=SAMPLE_CAP, trigger_sample_cap=SAMPLE_CAP,
                       native_rumble_mix=False, voice_suppression=False,
                       moonlight_native_rumble_must_be_disabled=True,
                       game_identity_source='manual selection; no automatic game switching',
                       status='custom settings; hardware sensation and stability not validated',
                       parameter_source_profile='profiles/' + request['base'])
        profile.pop('validation_evidence', None)
        # Reuse the real launcher validator with a synthetic node, without
        # querying PipeWire or running the generated command.
        build_command(profile, validation_nodes(profile))
        return profile

    def save(self, request):
        profile = self.validate(request)
        slug = request.get('slug')
        if not isinstance(slug, str) or not SLUG.fullmatch(slug):
            raise ValueError('文件名须为 1–64 位小写字母、数字、下划线或连字符，首位为字母或数字')
        if self.custom.is_symlink():
            raise ValueError('自定义配置目录不能是符号链接')
        self.custom.mkdir(exist_ok=True)
        profile_id = 'user/' + slug + '.json'
        path = self.path(profile_id)
        if path.exists():
            _, revision = self.load(profile_id)
            if not secrets.compare_digest(str(request.get('expected_revision', '')), revision):
                raise Conflict('同名配置已存在或已被修改，请重新载入或换一个文件名')
        raw = (json.dumps(profile, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.custom, prefix='.settings-', delete=False) as file:
                temporary = Path(file.name)
                file.write(raw)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return {'id': profile_id, 'revision': hashlib.sha256(raw).hexdigest(),
                'profile': profile, **self.commands(profile_id)}

    def delete(self, request):
        if not isinstance(request, dict):
            raise ValueError('请求必须是 JSON 对象')
        profile_id = request.get('id')
        path = self.path(profile_id)
        if not profile_id.startswith('user/'):
            raise ValueError('预置配置不能删除；只能删除自定义配置')
        try:
            _, revision = self.load(profile_id)
        except FileNotFoundError as exc:
            raise Conflict('配置已不存在，请刷新配置列表') from exc
        if not secrets.compare_digest(str(request.get('expected_revision', '')), revision):
            raise Conflict('配置已被修改，请重新载入后再删除')
        trash = self.custom / '.trash'
        if trash.is_symlink() or trash.resolve().parent != self.custom.resolve():
            raise ValueError('配置回收目录无效')
        trash.mkdir(exist_ok=True)
        target = trash / (path.stem + '-' + secrets.token_hex(16) + '.json')
        os.replace(path, target)
        return {'id': profile_id, 'recovery_path': str(target.relative_to(self.root)),
                'message': '已删除自定义配置，原文件已移入配置回收目录；未停止任何运行中的程序'}


def make_server(store=None, port=0, runtime=None):
    store = store or ProfileStore()
    runtime = runtime or RuntimeManager(store)
    baselines = BaselineManager(store, runtime)
    pcm_record = PcmRecordController(store.root, runtime)
    pcm_diagnostic = PcmRecordController(store.root, runtime)
    # Session-scoped grant for automatic PCM starts; a service restart clears it.
    pcm_grant = SessionGrant()
    direct_lifecycle = DirectLifecycle(direct_preflight.guards())
    lifecycle_lock = threading.RLock()

    def direct_status():
        with lifecycle_lock:
            preflight = direct_preflight.preflight(pcm_record.forward_socket)
            runtime_state = runtime.status()
            if direct_lifecycle.phase == RUNNING and not runtime_state.get('active'):
                direct_lifecycle.move(STOPPING, 'RuntimeManager PCM session ended')
            if direct_lifecycle.phase == STOPPING and not runtime_state.get('active'):
                direct_lifecycle.move(IDLE, 'RuntimeManager completed PCM stop and cleanup')
            return {'granted': pcm_grant.granted,
                    'lifecycle': direct_lifecycle.status(),
                    'preflight': preflight,
                    'consumer_autostarted': False,
                    'message': 'PCM 消费者仅在点击启动后由 RuntimeManager 托管；状态读取只执行只读预检。'}
    token = secrets.token_urlsafe(32)
    revision = code_revision(store.root)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, *_):
            pass  # Never log the per-session token or posted settings.

        def reply(self, status, body, mime='application/json; charset=utf-8'):
            raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(raw)

        def trusted(self):
            host = f'127.0.0.1:{self.server.server_port}'
            if self.headers.get('Host') != host:
                self.reply(403, {'error': '仅接受本机 127.0.0.1 地址'})
                return False
            origin = self.headers.get('Origin')
            if origin is not None and origin != 'http://' + host:
                self.reply(403, {'error': '拒绝跨来源访问'})
                return False
            return True

        def authorized(self):
            if not self.trusted():
                return False
            if not secrets.compare_digest(self.headers.get('X-Settings-Token', ''), token):
                self.reply(403, {'error': '会话已失效，请使用终端中的完整链接重新打开'})
                return False
            return True

        def do_GET(self):
            if urlsplit(self.path).path in ('/api/state', '/api/diagnostics', '/api/runtime', '/api/audio-sources', '/api/service', '/api/pcm-record', '/api/direct/status', '/api/pcm-diagnostic'):
                if not self.authorized():
                    return
                try:
                    route = urlsplit(self.path).path
                    if route == '/api/service':
                        self.reply(200, {'service': 'flydigi-settings', 'root': str(store.root),
                                         'pid': os.getpid(), 'revision': revision})
                        return
                    result = ({'nodes': audio_nodes(), 'scope': 'metadata only; no audio capture'}
                              if route == '/api/audio-sources' else runtime.status() if route == '/api/runtime'
                              else pcm_diagnostic.status() if route == '/api/pcm-diagnostic'
                              else pcm_record.status() if route == '/api/pcm-record'
                              else direct_status() if route == '/api/direct/status'
                              else store.diagnostics() if route == '/api/diagnostics' else store.state())
                    self.reply(200, result)
                except (ValueError, OSError, subprocess.SubprocessError) as exc:
                    self.reply(400, {'error': str(exc)})
                return
            if not self.trusted():
                return
            assets = {'/': ('index.html', 'text/html; charset=utf-8'),
                      '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
                      '/style.css': ('style.css', 'text/css; charset=utf-8')}
            resource = assets.get(urlsplit(self.path).path)
            if resource is None:
                self.reply(404, {'error': '页面不存在'})
                return
            self.reply(200, (ROOT / 'ui' / resource[0]).read_bytes(), resource[1])

        def do_POST(self):
            if not self.authorized():
                return
            route = urlsplit(self.path).path
            if route not in ('/api/validate', '/api/save', '/api/delete', '/api/runtime/start', '/api/runtime/stop', '/api/runtime/moonlight',
                             '/api/baseline/check', '/api/baseline/update', '/api/pcm-record/prepare', '/api/pcm-record/stop',
                             '/api/direct/grant', '/api/direct/revoke', '/api/pcm-diagnostic/prepare', '/api/pcm-diagnostic/stop', '/api/runtime/observer'):
                self.reply(404, {'error': '接口不存在'})
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 16384:
                    raise ValueError('请求大小无效')
                if self.headers.get_content_type() != 'application/json':
                    raise ValueError('需要 JSON 请求')
                request = json.loads(self.rfile.read(length))
                if route == '/api/baseline/check':
                    result = baselines.inspect(request)
                elif route == '/api/baseline/update':
                    result = baselines.adopt(request)
                elif route == '/api/save':
                    result = store.save(request)
                elif route == '/api/delete':
                    current = runtime.status()
                    if current.get('active') and isinstance(request,dict) and current.get('profile_id') == request.get('id'):
                        raise RuntimeConflict('请先停止当前运行的配置，再删除')
                    result = store.delete(request)
                elif route == '/api/runtime/start':
                    if pcm_diagnostic.status().get('active'):
                        raise RuntimeConflict('诊断录制正在进行，请先停止诊断再开始游玩')
                    if isinstance(request, dict) and (request.get('grip_source') == 'pcm' or request.get('moonlight_rumble') is True):
                        if pcm_record.forward_socket is None or request.get('pcm_socket') != str(pcm_record.forward_socket):
                            raise RuntimeConflict('请先准备当前服务会话的连续 PCM 转发路径')
                        try:
                            pcm_gate.check_forward_directory(request.get('pcm_socket'), allow_existing=True)
                        except pcm_gate.PcmGateError as exc:
                            raise RuntimeConflict(str(exc))
                    result = runtime.start(request)
                    if isinstance(request, dict) and (request.get('grip_source') == 'pcm' or request.get('moonlight_rumble') is True):
                        with lifecycle_lock:
                            def bound_socket():
                                state = direct_preflight.socket_state(request.get('pcm_socket'))
                                return state['ok'], state['detail']
                            direct_lifecycle.guards = {CONSUMER_READY: bound_socket}
                            direct_lifecycle.move(CONSUMER_READY, 'PCM consumer supervisor bound the prepared socket')
                            direct_lifecycle.move(RUNNING, 'RuntimeManager PCM supervisor started')
                elif route == '/api/runtime/moonlight':
                    result = runtime.open_moonlight(request)
                elif route == '/api/runtime/observer':
                    result = runtime.set_observer(request)
                elif route == '/api/runtime/stop':
                    result = runtime.stop(request)
                    with lifecycle_lock:
                        if direct_lifecycle.phase == RUNNING:
                            direct_lifecycle.move(STOPPING, 'RuntimeManager PCM stop requested')
                elif route == '/api/pcm-diagnostic/prepare':
                    result = pcm_diagnostic.prepare(request)
                elif route == '/api/pcm-diagnostic/stop':
                    result = pcm_diagnostic.stop()
                elif route == '/api/pcm-record/prepare':
                    with lifecycle_lock:
                        if direct_lifecycle.phase in (RUNNING, STOPPING) and not runtime.status().get('active'):
                            if direct_lifecycle.phase == RUNNING:
                                direct_lifecycle.move(STOPPING, 'prior session ended')
                            direct_lifecycle.move(IDLE, 'prior session cleanup completed')
                    pcm_record.continuous = isinstance(request, dict) and request.get('mode') == 'continuous'
                    if pcm_record.continuous:
                        result = pcm_record.prepare({'seconds': 30, 'mode': 'continuous'})
                        if pcm_record.forward_socket is None and isinstance(result, dict) and result.get('forward_socket'):
                            pcm_record.forward_socket = Path(result['forward_socket'])
                    else:
                        result = pcm_record.prepare(request)
                    with lifecycle_lock:
                        if direct_lifecycle.phase == CONSUMER_READY:
                            direct_lifecycle.move(STOPPING, 'new PCM preparation replaces prior lifecycle')
                            direct_lifecycle.move(IDLE, 'prior lifecycle reset before new preparation')
                        elif direct_lifecycle.phase != IDLE:
                            direct_lifecycle.move(IDLE, 'new PCM preparation replaces prior lifecycle')
                        direct_lifecycle.guards = direct_preflight.guards(pcm_record.forward_socket)
                        if pcm_record.continuous:
                            direct_lifecycle.move(PREPARED, 'continuous PCM forward endpoint prepared')
                    result['direct_lifecycle'] = direct_lifecycle.status()
                elif route == '/api/pcm-record/stop':
                    if runtime.status().get('active'):
                        raise RuntimeConflict('PCM 游玩会话运行中；请先在持续游玩区停止，避免删除活动 socket 路径')
                    result = pcm_record.stop()
                elif route == '/api/direct/grant':
                    pcm_grant.grant()
                    result = {'granted': True, 'message': '本次服务会话内允许 PCM 持续模式自动启动；重启服务即失效。'}
                elif route == '/api/direct/revoke':
                    pcm_grant.revoke()
                    result = {'granted': False, 'lifecycle': direct_lifecycle.status(), 'message': '已撤销自动启动授权。'}
                else:
                    result = {'profile': store.validate(request), 'message': '配置校验通过；未启动采集或输出'}
                self.reply(200, result)
            except (Conflict, RuntimeConflict, OutputBusy, BaselineConflict) as exc:
                self.reply(409, {'error': str(exc)})
            except (ValueError, KeyError, OSError, TypeError) as exc:
                self.reply(400, {'error': str(exc)})

    class SettingsServer(HTTPServer):
        def server_close(self):
            try:
                pcm_grant.revoke()
                with lifecycle_lock:
                    if direct_lifecycle.phase not in (IDLE,):
                        # Service shutdown forgets the service-side phase; it does not signal a manually started consumer.
                        direct_lifecycle.phase = IDLE
                        direct_lifecycle.history.append(('service', IDLE, 'settings service closed'))
                runtime.close()
                pcm_record.close()
                pcm_diagnostic.close()
            finally:
                super().server_close()

    server = SettingsServer(('127.0.0.1', port), Handler)
    server.runtime = runtime
    server.direct_lifecycle = direct_lifecycle
    server.access_token = token
    server.code_revision = revision
    server.timeout = 0.5
    return server, f'http://127.0.0.1:{server.server_port}/#token={token}'


def open_browser(url):
    try:
        if webbrowser.open(url):
            return
    except Exception as exc:
        print('自动打开浏览器失败：' + str(exc), flush=True)
    print('请在浏览器中手动打开以下链接：\n' + url, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=18769)
    parser.add_argument('--open', action='store_true', help='Open the offline editor in the default browser')
    parser.add_argument('--reuse', action='store_true', help='Reopen the authenticated service for this project if running')
    parser.add_argument('--install-shortcut', action='store_true', help='Install application-menu shortcut only; no service/output start')
    args = parser.parse_args()
    if args.install_shortcut:
        print(desktop_shortcut(ROOT))
        return 0
    registry = ServiceRegistry(ROOT) if args.reuse else None
    server = None
    try:
        if registry is not None and not registry.acquire():
            existing = registry.wait_for_service()
            if not existing:
                parser.error('已有本项目设置进程，但无法安全验证其会话；请检查原启动终端，不会接管或停止它')
            url = f"http://127.0.0.1:{existing['port']}/#token={existing['token']}"
            print('已复用本项目设置服务，未启动采集或输出。', flush=True)
            if existing['revision'] != code_revision(ROOT):
                print('服务代码已更新：请先停止输出，再回原终端 Ctrl+C 退出并重新启动；不会自动中断会话。', flush=True)
            if args.open:
                open_browser(url)
            else:
                print(url, flush=True)
            return 0
        try:
            server, url = make_server(port=args.port)
        except OSError as exc:
            if not args.reuse or exc.errno != errno.EADDRINUSE or args.port == 0:
                raise
            print('默认端口被其他程序占用，使用空闲本机端口；不接管该程序。', flush=True)
            server, url = make_server(port=0)
        if registry is not None:
            registry.publish(server.server_port, server.access_token, server.code_revision)
    except (OSError, OverflowError, ValueError) as exc:
        if server is not None:
            server.server_close()
        if registry is not None:
            registry.close()
        parser.error(str(exc))
    print('本地设置与运行控制（仅明确点击启动后采集/输出）：\n' + url, flush=True)
    if args.open:
        threading.Thread(target=open_browser, args=(url,), daemon=True).start()
    done = threading.Event()
    old = {sig: signal.signal(sig,lambda *_:done.set()) for sig in (signal.SIGINT,signal.SIGTERM)}
    try:
        while not done.is_set():
            server.handle_request()
    finally:
        try:
            server.server_close()
        finally:
            if registry is not None:
                registry.close()
            for sig,handler in old.items():
                signal.signal(sig,handler)


if __name__ == '__main__':
    main()
