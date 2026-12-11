# SPDX-License-Identifier: GPL-3.0-or-later
"""Temporary files + local HTTP only. No PipeWire, evdev or HID interaction."""
import copy
import hashlib
import http.client
import json
import os
import socket
import shlex
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch,Mock
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from socket_test_support import skip_if_sandbox_network_denied
import settings_ui
from safety_limits import SAMPLE_CAP  # noqa: E402
from runtime_manager import RuntimeManager


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="flydigi settings ")
        self.root = Path(self.tmp.name)
        (self.root / 'profiles').mkdir()
        resources = {}
        for key in ('preset', 'auto_gain', 'trigger_preset', 'baseline'):
            path = self.root / key / 'default.json'
            path.parent.mkdir()
            path.write_text('{}')
            resources[key] = str(path)
        self.profile = {**resources, 'schema': 1, 'kind': 'experimental-audio-only-grip-profile',
                        'name': '测试配置', 'playback_application_name': 'Moonlight',
                        'audio_source_mode': 'application', 'audio_node_name': '', 'audio_target_serial': 0,
                        'gain': 0.3, 'sample_cap': SAMPLE_CAP, 'default_seconds': 10,
                        'grip_output': True,
                        'native_rumble_mode': 'off', 'native_rumble_gain': .5,
                        'peak_shaping': 'hard',
                        'voice_filter_profile': 'balanced',
                        'trigger_output': True, 'trigger_gain': 0.5333, 'trigger_mode': 'auto',
                        'trigger_sample_cap': SAMPLE_CAP, 'pressure_linked': True, 'duty_guard': True,
                        'voice_vad': False, 'voice_suppression': False, 'native_rumble_mix': False,
                        'validation_evidence': 'old-hardware-run.json'}
        self.base = self.root / 'profiles/base.json'
        self.base.write_text(json.dumps(self.profile))
        self.store = settings_ui.ProfileStore(self.root)
        self.payload = {'base':'base.json', 'slug':'my-profile',
                        'values':{key:self.profile[key] for key in settings_ui.EDITABLE}}

    def tearDown(self):
        self.tmp.cleanup()

    def test_optional_pcm_trigger_keys_are_accepted_and_validated(self):
        schema = self.store.state()['pcm_parameters']['pcm_rumble_trigger_multiplier']
        self.assertEqual((schema['default'], schema['ui_minimum'], schema['maximum'], schema['step']), (1, 0, 4, .1))
        self.payload['values'].update(pcm_rumble_trigger_multiplier=2, pcm_grip_gain=0.3, pcm_grip_boost=2, pcm_trigger=True, pcm_trigger_gain=0.3,
                                      pcm_trigger_mode='auto', pcm_trigger_motor='off',
                                      pcm_trigger_motor_release_ms=150.0, pcm_trigger_motor_pulse_ms=150.0)
        result = self.store.save(self.payload)
        loaded, _ = self.store.load(result['id'])
        self.assertTrue(loaded['pcm_trigger'])
        self.assertEqual(loaded['pcm_grip_boost'], 2)
        self.assertEqual(loaded['pcm_trigger_mode'], 'auto')

    def test_pcm_trigger_keys_are_optional(self):
        for key in ('pcm_rumble_trigger_multiplier', 'pcm_grip_gain', 'pcm_trigger', 'pcm_trigger_gain', 'pcm_trigger_mode', 'pcm_trigger_motor'):
            self.payload['values'].pop(key, None)
        self.store.save(self.payload)

    def test_dsp_and_pcm_trigger_settings_save_independently(self):
        self.payload['values'].update(pcm_trigger=True, pcm_trigger_gain=.2,
                                      pcm_rumble_trigger_multiplier=1,
                                      dsp_rumble_trigger=True, dsp_rumble_trigger_gain=.7,
                                      dsp_rumble_trigger_multiplier=3, dsp_rumble_trigger_mode='auto',
                                      dsp_rumble_trigger_motor='off',
                                      dsp_rumble_trigger_motor_release_ms=150,
                                      dsp_rumble_trigger_motor_pulse_ms=150)
        result = self.store.save(self.payload)
        loaded, _ = self.store.load(result['id'])
        self.assertEqual(loaded['pcm_trigger_gain'], .2)
        self.assertNotIn('dsp_rumble_trigger_gain', loaded)
        self.assertNotIn('dsp_rumble_trigger_gain', self.store.state()['pcm_parameters'])
        self.assertEqual((loaded['pcm_rumble_trigger_multiplier'], loaded['dsp_rumble_trigger_multiplier']), (1, 3))

    def test_pcm_edit_preserves_legacy_dsp_policy(self):
        self.profile.update(pcm_trigger=True, pcm_rumble_trigger_multiplier=2)
        self.base.write_text(json.dumps(self.profile))
        self.payload['values'].update(pcm_trigger=False, pcm_rumble_trigger_multiplier=4)
        result = self.store.save(self.payload)
        loaded, _ = self.store.load(result['id'])
        self.assertTrue(loaded['dsp_rumble_trigger'])
        self.assertEqual(loaded['dsp_rumble_trigger_multiplier'], 2)
        self.assertFalse(loaded['pcm_trigger'])
        self.assertEqual(loaded['pcm_rumble_trigger_multiplier'], 4)

    def test_invalid_dsp_trigger_settings_are_rejected(self):
        for values in ({'dsp_rumble_trigger': 'yes'},
                       {'dsp_rumble_trigger_multiplier': 5},
                       {'dsp_rumble_trigger_mode': 'auto', 'dsp_rumble_trigger_motor': 'hold'}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                settings_ui.validate_pcm_trigger_values(values)

    def test_invalid_pcm_trigger_values_are_refused(self):
        bad = [{'pcm_trigger_mode': 'bogus'}, {'pcm_trigger_motor': 'buzz'},
               {'pcm_trigger_gain': 0}, {'pcm_trigger_gain': 1.5},
               {'pcm_rumble_trigger_multiplier': -1}, {'pcm_rumble_trigger_multiplier': 5},
               {'pcm_rumble_trigger_multiplier': True}, {'pcm_rumble_trigger_multiplier': float('nan')},
               {'pcm_grip_gain': 0}, {'pcm_grip_gain': 1.5},
               {'pcm_grip_boost': 0.9}, {'pcm_grip_boost': 4.1}, {'pcm_grip_boost': True},
               {'pcm_trigger_motor_release_ms': 1001}, {'pcm_trigger': 'yes'},
               {'pcm_trigger_mode': 'auto', 'pcm_trigger_motor': 'hold'}]
        for extra in bad:
            with self.subTest(extra=extra):
                payload = copy.deepcopy(self.payload)
                payload['values'].update(extra)
                with self.assertRaises(ValueError):
                    self.store.validate(payload)

    def test_custom_roundtrip_preserves_source_and_does_not_inherit_acceptance(self):
        before = self.base.read_bytes()
        result = self.store.save(self.payload)
        loaded, revision = self.store.load(result['id'])
        self.assertEqual(self.base.read_bytes(), before)
        self.assertEqual(loaded['sample_cap'], SAMPLE_CAP)
        self.assertFalse(loaded['voice_vad'])
        self.assertNotIn('validation_evidence', loaded)
        self.assertIn('not validated', loaded['status'])
        self.assertEqual(result['revision'], revision)
        self.assertEqual(revision, hashlib.sha256(self.store.path(result['id']).read_bytes()).hexdigest())
        self.assertIn('--print-command', result['inspect_command'])
        self.assertNotIn('--run', result['inspect_command'])
        command = shlex.split(result['launch_command'])
        self.assertEqual(command, ['python3', str(self.root / 'tools/live_supervisor.py'),
                                   '--profile', str(self.store.path(result['id'])),
                                   '--seconds', '30', '--cycles', '0', '--run', '--rumble-off'])
        self.assertNotIn('--print-command', command)
        self.assertEqual(shlex.split(result['test_command']),
                         ['python3', str(self.root / 'tools/start_moonlight.py'),
                          '--profile', str(self.store.path(result['id'])), '--run', '--rumble-off'])
        self.assertEqual(self.store.state()['profiles'][1]['launch_command'], result['launch_command'])

    def test_conflict_prevents_accidental_overwrite(self):
        first = self.store.save(self.payload)
        changed = copy.deepcopy(self.payload)
        changed['values']['gain'] = 0.4
        with self.assertRaises(settings_ui.Conflict): self.store.save(changed)
        changed['expected_revision'] = first['revision']
        second = self.store.save(changed)
        self.assertNotEqual(second['revision'], first['revision'])
        with self.assertRaises(settings_ui.Conflict): self.store.save(changed)

    def test_program_audio_roundtrip_without_desktop_lookup(self):
        request = copy.deepcopy(self.payload)
        request['slug'] = 'audio-application'
        request['values'].update(audio_source_mode='application', playback_application_name='Music Player',
                                 audio_node_name='player-stream', audio_target_serial=55)
        with patch('settings_ui.audio_nodes', side_effect=AssertionError('no desktop lookup')):
            saved = self.store.save(request)
        profile, _ = self.store.load(saved['id'])
        self.assertEqual(profile['audio_source_mode'], 'application')
        self.assertEqual(profile['audio_target_serial'], 55)

    def test_system_audio_mode_is_rejected(self):
        request = copy.deepcopy(self.payload)
        request['values'].update(audio_source_mode='system', audio_node_name='speakers')
        with self.assertRaises(ValueError):
            self.store.validate(request)

    def test_legacy_editor_payload_preserves_application_default(self):
        request = copy.deepcopy(self.payload)
        for field in settings_ui.AUDIO_FIELDS:
            request['values'].pop(field)
        self.assertEqual(self.store.validate(request)['audio_source_mode'], 'application')

    def test_native_overlay_roundtrip_and_command_confirmation(self):
        request = copy.deepcopy(self.payload)
        request['values'].update(native_rumble_mode='overlay',native_rumble_gain=.35)
        with self.assertRaisesRegex(ValueError,'暂不可用'):
            self.store.save(request)
        request['values']['native_rumble_gain']=float('nan')
        with self.assertRaises(ValueError):self.store.validate(request)

    def test_peak_shaping_roundtrip_and_legacy_default(self):
        request=copy.deepcopy(self.payload)
        request['values']['peak_shaping']='soft'
        saved=self.store.save(request)
        profile,_=self.store.load(saved['id'])
        self.assertEqual(profile['peak_shaping'],'soft')
        request['values']['peak_shaping']='boost'
        with self.assertRaises(ValueError):self.store.validate(request)
        request['values'].pop('peak_shaping')
        self.assertEqual(self.store.validate(request)['peak_shaping'],'hard')

    def test_strong_voice_filter_roundtrip_and_legacy_default(self):
        request=copy.deepcopy(self.payload)
        request['values'].update(voice_vad=True,voice_filter_profile='strong')
        saved=self.store.save(request)
        self.assertEqual(self.store.load(saved['id'])[0]['voice_filter_profile'],'strong')
        request['values']['voice_filter_profile']='unknown'
        with self.assertRaises(ValueError):self.store.validate(request)
        request['values'].pop('voice_filter_profile')
        self.assertEqual(self.store.validate(request)['voice_filter_profile'],'balanced')

    def test_moderate_voice_filter_roundtrip(self):
        request=copy.deepcopy(self.payload)
        request['values'].update(voice_vad=True,voice_filter_profile='moderate')
        saved=self.store.save(request)
        self.assertEqual(self.store.load(saved['id'])[0]['voice_filter_profile'],'moderate')

    def test_rejects_unsafe_fields_numbers_and_resource_paths(self):
        invalid = [('gain', True), ('gain', float('nan')), ('trigger_gain', 1.1),
                   ('default_seconds', 31), ('default_seconds', 1.5),
                   ('voice_vad', 'false'), ('sample_cap', 0.2),
                   ('trigger_mode', 'unknown'), ('preset', '/etc/passwd'), ('name', 'bad\nname')]
        for key, value in invalid:
            request = copy.deepcopy(self.payload); request['values'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.store.save(request)
        self.assertFalse(self.store.custom.exists())

    def test_rejects_traversal_and_symlinks(self):
        for profile_id in ('../base.json', '/tmp/base.json', 'user/../../base.json'):
            with self.assertRaises(ValueError): self.store.load(profile_id)
        for slug in ('../x', '', 'x/y', 'X', 'a' * 65):
            with self.assertRaises(ValueError): self.store.save(dict(self.payload, slug=slug))
        (self.root / 'profiles/link.json').symlink_to(self.base)
        with self.assertRaises(ValueError): self.store.load('link.json')
        outside = self.root / 'outside'; outside.mkdir()
        self.store.custom.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError): self.store.save(self.payload)

    def test_catalog_marks_known_incompatible_and_missing_resources(self):
        bad = Path(self.profile['preset']).parent / 'v1-x-grip-textured-pulse-v2.json'
        bad.write_text('{}')
        state = self.store.state()
        option = next(p for p in state['catalog']['preset'] if p['path'] == str(bad))
        self.assertFalse(option['supported'])
        request = copy.deepcopy(self.payload); request['values']['preset'] = str(bad)
        with self.assertRaises(ValueError): self.store.validate(request)
        Path(self.profile['auto_gain']).unlink()
        self.assertFalse(self.store.state()['catalog']['auto_gain'][0]['available'])
        with self.assertRaises(ValueError): self.store.validate(self.payload)

    def test_no_playback_or_process_invoked_during_editor_operations(self):
        with patch('start_moonlight.playback_nodes', side_effect=AssertionError('no audio metadata query')), \
             patch('subprocess.Popen', side_effect=AssertionError('no child process')):
            self.store.state(); self.store.validate(self.payload)
            result = self.store.save(self.payload)
            self.store.delete({'id': result['id'], 'expected_revision': result['revision']})

    def test_diagnostics_metadata_error_does_not_invent_silence(self):
        with patch('settings_ui.playback_nodes',side_effect=OSError('desktop socket unavailable')), \
             patch('settings_ui.candidates',return_value=[]):
            report=self.store.diagnostics()
        self.assertEqual(report['records'],[])
        self.assertEqual(report['current_metadata']['playback']['state'],'unavailable')
        self.assertFalse(report['current_metadata']['device']['identity_queried'])
        with patch('settings_ui.playback_nodes',return_value=[{'app':'Moonlight','serial':7},{'app':'Other','serial':8}]), \
             patch('settings_ui.candidates',return_value=['/dev/hidraw-fixture']):
            report=self.store.diagnostics()
        self.assertEqual(report['current_metadata']['playback']['state'],'unique')
        self.assertEqual(report['current_metadata']['playback']['nodes'][0]['serial'],7)

    def test_delete_custom_recoverable_and_refuses_stale_or_builtin(self):
        result = self.store.save(self.payload)
        request = {'id': result['id'], 'expected_revision': result['revision']}
        original = self.store.path(result['id']).read_bytes()
        for invalid in ({'id':'base.json','expected_revision':self.store.load('base.json')[1]},
                        {'id':'../base.json','expected_revision':result['revision']},
                        {'id':result['id']}, {'id':result['id'],'expected_revision':'stale'}):
            with self.assertRaises(ValueError): self.store.delete(invalid)
        self.assertEqual(self.store.path(result['id']).read_bytes(), original)
        deleted = self.store.delete(request)
        self.assertFalse(self.store.path(result['id']).exists())
        self.assertEqual((self.root / deleted['recovery_path']).read_bytes(), original)
        self.assertEqual([item['id'] for item in self.store.state()['profiles']], ['base.json'])
        self.assertTrue(self.base.is_file())
        with self.assertRaises(settings_ui.Conflict): self.store.delete(request)

    def test_delete_rejects_linked_trash_and_external_changes(self):
        result = self.store.save(self.payload)
        request = {'id':result['id'], 'expected_revision':result['revision']}
        path = self.store.path(result['id'])
        path.write_text(path.read_text() + ' ')
        with self.assertRaises(settings_ui.Conflict): self.store.delete(request)
        request['expected_revision'] = self.store.load(result['id'])[1]
        outside = self.root / 'outside'; outside.mkdir()
        (self.store.custom / '.trash').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError): self.store.delete(request)
        self.assertTrue(path.exists())
        self.assertEqual(list(outside.iterdir()), [])

    def test_loopback_api_auth_origin_save_and_asset_scope(self):
        try:
            server, url = settings_ui.make_server(self.store,runtime=RuntimeManager(self.store,self.root/'owner.lock'))
        except PermissionError as exc:
            skip_if_sandbox_network_denied(self, exc, 'loopback HTTP socket')
            raise
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        target = urlsplit(url)
        token = target.fragment.split('=', 1)[1]
        connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
        def call(method, path, payload=None, headers=None):
            base = {'X-Settings-Token':token}
            if payload is not None: base['Content-Type'] = 'application/json'
            base.update(headers or {})
            connection.request(method, path, body=json.dumps(payload) if payload is not None else None, headers=base)
            response = connection.getresponse()
            raw = response.read()
            return response, raw
        try:
            response, _ = call('GET','/api/state',headers={'X-Settings-Token':'wrong'})
            self.assertEqual(response.status,403)
            response, _ = call('GET','/api/service',headers={'X-Settings-Token':'wrong'})
            self.assertEqual(response.status,403)
            response, body = call('GET','/api/service')
            self.assertEqual(response.status,200)
            self.assertEqual(json.loads(body)['service'],'flydigi-settings')
            response, _ = call('POST','/api/runtime/start',dict(self.payload, grip_source='pcm',
                pcm_confirmed=True, pcm_socket='/tmp/not-prepared.sock', rumble_off=True,
                expected_revision=self.store.load('base.json')[1]))
            self.assertEqual(response.status,409)
            with patch('settings_ui.direct_preflight.preflight', return_value={'ok':False,'checks':{}}):
                response, body = call('GET','/api/direct/status')
                self.assertEqual(response.status,200)
                direct = json.loads(body)
                self.assertEqual(direct['lifecycle']['phase'],'idle')
                self.assertFalse(direct['consumer_autostarted'])
                self.assertFalse(direct['preflight']['ok'])
                response, _ = call('POST','/api/direct/consumer-ready',{})
                self.assertEqual(response.status,404)
            with patch.object(settings_ui.PcmRecordController, 'prepare', return_value={
                    'active':True, 'forward_socket':'/tmp/forward.sock'}), \
                 patch('settings_ui.direct_preflight.preflight', return_value={'ok':False,'checks':{}}):
                response, body = call('POST','/api/pcm-record/prepare',{'mode':'continuous','seconds':30})
                self.assertEqual(response.status,200)
                self.assertEqual(json.loads(body)['direct_lifecycle']['phase'],'prepared')
                response, body = call('GET','/api/direct/status')
                self.assertEqual(json.loads(body)['lifecycle']['phase'],'prepared')
                response, _ = call('POST','/api/direct/consumer-ready',{})
                self.assertEqual(response.status,404)
            response, body = call('POST','/api/direct/revoke',{})
            self.assertEqual(response.status,200)
            self.assertEqual(json.loads(body)['lifecycle']['phase'],'prepared')
            response, _ = call('POST','/api/save',self.payload,{'Origin':'http://evil.invalid'})
            self.assertEqual(response.status,403)
            self.assertFalse(self.store.custom.exists())
            response, _ = call('GET','/',headers={'Host':'evil.invalid'})
            self.assertEqual(response.status,403)
            response, body = call('GET','/api/state')
            self.assertEqual(response.status,200)
            self.assertFalse(json.loads(body)['policy']['automatic_hardware_output'])
            response, _ = call('GET', '/api/audio-sources', headers={'X-Settings-Token': 'wrong'})
            self.assertEqual(response.status, 403)
            with patch('settings_ui.audio_nodes', return_value=[{'serial': 7, 'app': 'Player'}]):
                response, body = call('GET', '/api/audio-sources')
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(body)['nodes'][0]['app'], 'Player')
            response,_=call('POST','/api/runtime/start',{'rumble_off':True},{'Origin':'http://evil.invalid'})
            self.assertEqual(response.status,403)
            with patch('runtime_manager.subprocess.Popen') as spawn:
                response,_=call('POST','/api/runtime/start',{})
                self.assertEqual(response.status,400)
                spawn.assert_not_called()
            response,body=call('GET','/api/runtime')
            self.assertEqual(response.status,200)
            self.assertFalse(json.loads(body)['active'])
            response, _ = call('GET','/api/diagnostics',headers={'X-Settings-Token':'wrong'})
            self.assertEqual(response.status,403)
            with patch('settings_ui.playback_nodes',return_value=[]), \
                 patch('settings_ui.candidates',return_value=[]):
                response, body = call('GET','/api/diagnostics')
            self.assertEqual(response.status,200)
            self.assertEqual(json.loads(body)['current_metadata']['playback']['state'],'absent')
            self.assertEqual(json.loads(body)['records'],[])
            response, body = call('POST','/api/validate',self.payload)
            self.assertEqual(response.status,200)
            self.assertFalse(self.store.custom.exists())
            response, body = call('POST','/api/save',self.payload)
            self.assertEqual(response.status,200)
            saved = json.loads(body)
            self.assertEqual(saved['id'],'user/my-profile.json')
            response, _ = call('POST','/api/save',self.payload)
            self.assertEqual(response.status,409)
            with patch('settings_ui.BaselineManager.inspect', return_value={'message':'fixture comparison'}) as check:
                response, _ = call('POST', '/api/baseline/check', {}, {'X-Settings-Token':'wrong'})
                self.assertEqual(response.status,403)
                check.assert_not_called()
                response, body = call('POST', '/api/baseline/check', {'id':saved['id']})
                self.assertEqual(response.status,200)
                self.assertEqual(json.loads(body)['message'],'fixture comparison')
            with patch('settings_ui.BaselineManager.adopt', side_effect=settings_ui.BaselineConflict('fixture conflict')):
                response, _ = call('POST', '/api/baseline/update', {})
                self.assertEqual(response.status,409)
            for path in ('/api/run', '/api/stop', '/../tools/settings_ui.py'):
                response, _ = call('GET',path)
                self.assertEqual(response.status,404)
            for path in ('/','/app.js','/style.css'):
                response, body = call('GET',path)
                self.assertEqual(response.status,200)
                self.assertGreater(len(body),100)
                self.assertIn("frame-ancestors 'none'",response.getheader('Content-Security-Policy'))
            deletion = {'id':saved['id'],'expected_revision':saved['revision']}
            response, _ = call('POST','/api/delete',deletion,{'X-Settings-Token':'wrong'})
            self.assertEqual(response.status,403)
            response, _ = call('POST','/api/delete',deletion,{'Origin':'http://evil.invalid'})
            self.assertEqual(response.status,403)
            self.assertTrue(self.store.path(saved['id']).is_file())
            response, _ = call('POST','/api/delete',dict(deletion,expected_revision='stale'))
            self.assertEqual(response.status,409)
            response, body = call('POST','/api/delete',deletion)
            self.assertEqual(response.status,200)
            self.assertTrue((self.root / json.loads(body)['recovery_path']).is_file())
            self.assertFalse(self.store.path(saved['id']).exists())
        finally:
            connection.close(); server.shutdown(); server.server_close(); thread.join(timeout=3)

    def test_runtime_routes_and_active_profile_deletion_guard(self):
        saved=self.store.save(self.payload)
        runtime=Mock(spec=RuntimeManager)
        runtime.status.return_value={'phase':'running','active':True,'profile_id':saved['id'],'session_id':'fixture'}
        runtime.start.return_value=runtime.status.return_value
        runtime.stop.return_value={'phase':'stopping','active':True,'session_id':'fixture'}
        try:
            server,url=settings_ui.make_server(self.store,runtime=runtime)
        except PermissionError as exc:
            skip_if_sandbox_network_denied(self, exc, 'loopback HTTP socket')
            raise
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        token=urlsplit(url).fragment.split('=',1)[1]
        connection=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=3)
        def post(route,body):
            connection.request('POST',route,json.dumps(body),{'X-Settings-Token':token,'Content-Type':'application/json'})
            response=connection.getresponse();data=json.loads(response.read());return response.status,data
        try:
            request={'id':saved['id'],'expected_revision':saved['revision'],'rumble_off':True}
            status,_=post('/api/runtime/start',request);self.assertEqual(status,200)
            runtime.start.assert_called_once_with(request)
            status,_=post('/api/delete',{'id':saved['id'],'expected_revision':saved['revision']})
            self.assertEqual(status,409);self.assertTrue(self.store.path(saved['id']).exists())
            status,data=post('/api/runtime/stop',{'session_id':'fixture'})
            self.assertEqual(status,200);self.assertEqual(data['phase'],'stopping')
            runtime.stop.assert_called_once_with({'session_id':'fixture'})
        finally:
            connection.close();server.shutdown();server.server_close();thread.join(timeout=3)
        runtime.close.assert_called_once()

    def test_pcm_start_requires_reserved_socket_without_separate_grant(self):
        saved=self.store.save(self.payload)
        pcm_dir=self.root/'pcm-fixture';pcm_dir.mkdir(mode=0o700)
        os.chmod(pcm_dir,0o700)
        pcm_socket=str(pcm_dir/'feed.sock')
        runtime=Mock(spec=RuntimeManager)
        runtime.status.return_value={'phase':'idle','active':False}
        def start_pcm(request):
            bound=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
            bound.bind(request['pcm_socket']);os.chmod(request['pcm_socket'],0o600)
            runtime._pcm_socket=bound
            return {'phase':'running','active':True,'session_id':'pcm-fixture'}
        runtime.start.side_effect=start_pcm
        runtime.stop.return_value={'phase':'stopping','active':True,'session_id':'pcm-fixture'}
        server,url=settings_ui.make_server(self.store,runtime=runtime)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        token=urlsplit(url).fragment.split('=',1)[1]
        connection=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=3)
        def post(path,body):
            connection.request('POST',path,json.dumps(body),{'X-Settings-Token':token,'Content-Type':'application/json'})
            response=connection.getresponse();data=json.loads(response.read());return response.status,data
        try:
            with patch.object(settings_ui.PcmRecordController,'prepare',return_value={
                    'active':True,'forward_socket':pcm_socket}), \
                 patch('settings_ui.direct_preflight.preflight',return_value={'ok':True,'checks':{}}):
                status,_=post('/api/pcm-record/prepare',{'mode':'continuous','seconds':30})
                self.assertEqual(status,200)
                request={'id':saved['id'],'expected_revision':saved['revision'],'rumble_off':True,
                         'grip_source':'pcm','pcm_confirmed':True,'pcm_socket':pcm_socket}
                status,error=post('/api/runtime/start',request)
                self.assertEqual(status,200)
                forwarded=runtime.start.call_args.args[0]
                self.assertEqual(forwarded['pcm_socket'],request['pcm_socket'])
                self.assertEqual(server.direct_lifecycle.phase,'running')
                status,_=post('/api/runtime/stop',{'session_id':'pcm-fixture'})
                self.assertEqual(status,200)
                self.assertEqual(server.direct_lifecycle.phase,'stopping')
        finally:
            if getattr(runtime,'_pcm_socket',None):runtime._pcm_socket.close()
            connection.close();server.shutdown();server.server_close();thread.join(timeout=3)


if __name__ == '__main__': unittest.main()
