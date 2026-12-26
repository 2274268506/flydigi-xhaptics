# SPDX-License-Identifier: GPL-3.0-or-later
import http.client
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root/'windows'), str(root/'tools'), str(root)]
import win_web as web


class WebTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, LOCALAPPDATA=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.server = web.Server()
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def post(self, action, values=None, **headers):
        conn = http.client.HTTPConnection(self.server.host, timeout=3)
        try:
            auth = {'X-Token': self.server.token, 'Content-Type':'application/json',
                    'Origin':'http://' + self.server.host}
            conn.request('POST', '/api', json.dumps(dict(action=action, settings=values)),
                         {**auth, **headers})
            res = conn.getresponse()
            return res.status, json.loads(res.read())
        finally:
            conn.close()

    def test_linux_controls_migrate_and_remain_independent(self):
        old = dict(web.DEFAULTS)
        del old['tuning']
        data = web.validated(old)
        self.assertEqual(data, web.DEFAULTS)
        opts = data['tuning']
        opts['pcm'].update(fallback=False, boost=1.7, response='auto')
        opts['dsp'].update(motor='hold', release_ms=370, route='auto', rumble_trigger=False)
        opts.update(seconds=7, shaping='soft')
        self.assertEqual(self.post('save', data)[0], 200)
        saved = web.Dashboard().status()['settings']
        self.assertEqual(saved, data)
        pcm = web.playback_settings(saved)['options']
        dsp = web.playback_settings(dict(saved, mode='dsp'))['options']
        self.assertEqual((pcm['fallback'], pcm['boost'], pcm['motor']), (False, 1.7, 'off'))
        self.assertEqual((dsp['response'], dsp['motor'], dsp['release_ms']), ('linear', 'hold', 370))
        self.assertNotIn('boost', dsp)
        self.assertFalse(dsp['rumble_trigger'])
        self.assertEqual(pcm['shaping'], dsp['shaping'])
        self.assertEqual(web.DEFAULTS['tuning']['pcm']['boost'], 1)

    def test_reject_unsafe_or_inconsistent_tuning(self):
        for target, values in [('pcm', dict(boost=4.1)), ('pcm', dict(boost=True)),
                               ('pcm', dict(fallback=1)), ('pcm', dict(motor='pulse', response='auto')),
                               ('dsp', dict(route='bad')), ('dsp', dict(voice_vad=True)),
                               ('dsp', dict(pulse_ms=-1)), ('dsp', dict(release_ms=1001))]:
            data = web.validated(web.DEFAULTS)
            data['tuning'][target].update(values)
            self.assertEqual(self.post('save', data)[0], 400)
        for change in (dict(pressure_linked=False), dict(seconds=0), dict(seconds=31), dict(shaping='none')):
            data = dict(web.DEFAULTS, triggers=True, tuning=dict(web.TUNING, **change))
            self.assertEqual(self.post('save', data)[0], 400)

    def test_observation_needs_no_baseline_and_never_calls_play(self):
        started = threading.Event()
        def observe(exe, mode, stop, publish):
            publish(phase='observing', observation=dict(session_packets=14))
            started.set()
            stop.wait(3)
        with patch.object(web, 'observe', observe), patch.object(web, 'play') as play, patch.object(web, 'controller') as ctrl:
            self.assertEqual(self.post('observe', web.DEFAULTS)[0], 200)
            self.assertTrue(started.wait(1))
            self.assertEqual(self.post('status')[1]['observation']['session_packets'], 14)
            self.assertEqual(self.post('play', web.DEFAULTS)[0], 400)
            self.assertEqual(self.post('stop')[0], 200)
            self.server.app.thread.join(2)
            ctrl.assert_not_called()
            play.assert_not_called()

    def test_short_test_requires_baseline_and_passes_limit(self):
        settings = dict(web.DEFAULTS, tuning=dict(web.TUNING, seconds=9))
        with patch.object(web, 'play') as play:
            self.assertEqual(self.post('test', settings)[0], 400)
            web.baseline_file().write_text('{}')
            self.assertEqual(self.post('test', settings)[0], 200)
            self.server.app.thread.join(2)
            self.assertEqual(play.call_args.kwargs['seconds'], 9)

    def test_scheme_lifecycle_and_persistence(self):
        settings = dict(web.DEFAULTS, gain=.62, precise=True, mode='dsp',
                        dsp=dict(web.DEFAULTS['dsp'], content='movie', engine='custom', triggers=True))
        data = dict(format='xhaptics-windows-v1', name='电影', settings=settings)
        self.assertEqual(self.post('scheme_create', data)[0], 200)
        self.assertEqual(web.Dashboard().schemes, {'电影': settings})
        self.assertEqual(self.post('scheme_create', dict(data, settings=web.DEFAULTS))[0], 400)
        self.assertEqual(self.post('scheme_apply', {'name': '电影'})[1]['settings'], settings)
        self.assertEqual(web.Dashboard().status()['matches'], ['电影'])
        self.assertEqual(self.post('save', web.DEFAULTS)[0], 200)
        self.assertEqual(web.Dashboard().schemes['电影'], settings)
        data['settings'] = dict(settings, gain=.15)
        self.assertEqual(self.post('scheme_update', data)[0], 200)
        self.assertEqual(self.post('scheme_apply', data)[1]['settings']['gain'], .15)
        self.assertEqual(self.post('scheme_delete', data)[1]['schemes'], [])
        self.assertEqual(web.Dashboard().status()['settings']['gain'], .15)
        self.assertEqual(self.post('scheme_apply', data)[0], 400)

    def test_scheme_rejects_invalid_import_and_active_edits(self):
        data = dict(format='xhaptics-windows-v1', name='测试', settings=web.DEFAULTS)
        for changes in (dict(name=' '), dict(name='x'*33), dict(name='a\nb'),
                        dict(format='other'), dict(baseline={}), dict(settings=dict(web.DEFAULTS, gain=9)),
                        dict(settings=dict(web.DEFAULTS, device='fake'))):
            self.assertEqual(self.post('scheme_create', dict(data, **changes))[0], 400)
        self.assertFalse(self.server.app.library.exists())
        self.server.app.state['task'] = 'play'
        for action in ('scheme_create', 'scheme_update', 'scheme_apply', 'scheme_delete'):
            self.assertEqual(self.post(action, data)[0], 400)

    def test_invalid_library_is_preserved(self):
        self.server.app.library.write_text('{', encoding='utf-8')
        app = web.Dashboard()
        self.assertTrue(app.status()['library_error'])
        with self.assertRaises(ValueError):
            app.action('scheme_create', dict(format='xhaptics-windows-v1', name='测试', settings=web.DEFAULTS))
        self.assertEqual(app.library.read_text(), '{')
        app.action('save', web.DEFAULTS)

    def test_diagnostics_stale_and_final_counts(self):
        app = self.server.app
        app.state.update(task='play', phase='active')
        app.publish(diagnostic={'reports': 42})
        self.assertFalse(app.status()['diagnostic_stale'])
        app.last_sample -= 4
        self.assertTrue(app.status()['diagnostic_stale'])
        app.action('stop')
        app.publish(diagnostic={'reports': 48}, reports=48, nonzero=26, phase='active')
        self.assertEqual(app.status()['phase'], 'stopping')
        self.assertEqual(app.status()['diagnostic']['reports'], 48)
        self.assertFalse(app.status()['diagnostic_stale'])

    def test_live_observer_does_not_interrupt_play_and_records_outcome(self):
        started = threading.Event()
        def play(exe, **kwargs):
            kwargs['publish'](phase='active', diagnostic=dict(packets=14, signal=3, reports=31, nonzero=6))
            started.set()
            kwargs['stop'].wait(3)
        web.baseline_file().write_text('{}')
        with patch.object(web, 'play', side_effect=play) as player, patch.object(web, 'observe') as observer:
            self.assertEqual(self.post('live_observer', True)[0], 400)
            self.assertEqual(self.post('play', web.DEFAULTS)[0], 200)
            self.assertTrue(started.wait(1))
            self.assertEqual(self.post('live_observer', 1)[0], 400)
            _, status = self.post('live_observer', True)
            self.assertTrue(status['live_observer'])
            self.assertEqual(status['diagnostic']['packets'], 14)
            self.assertFalse(self.post('live_observer', False)[1]['live_observer'])
            self.assertFalse(self.server.app.stop.is_set())
            self.assertEqual(self.post('live_observer', True)[0], 200)
            self.assertEqual(self.post('stop')[0], 200)
            self.server.app.thread.join(2)
            _, status = self.post('status')
            self.assertFalse(status['live_observer'])
            row, = status['history']
            self.assertEqual((row['task'], row['packets'], row['nonzero']), ('play', 14, 6))
            self.assertTrue(row['stopped'])
            observer.assert_not_called()
            player.assert_called_once()

    def test_recent_sessions_evict_oldest_and_keep_failures(self):
        app = self.server.app
        with patch.object(web, 'observe', side_effect=[None] * 20 + [RuntimeError('管道不可用')]):
            for i in range(21):
                app.action('observe', dict(web.DEFAULTS, mode='pcm' if i == 0 else 'dsp'))
                app.thread.join(2)
        history = app.status()['history']
        self.assertEqual(len(history), 20)
        self.assertTrue(history[0]['error'])
        self.assertFalse(history[1]['error'])
        self.assertEqual({row['mode'] for row in history}, {'dsp'})

    def test_readonly_baseline_diff_distinguishes_config_from_identity(self):
        identity = dict(device_type=153, features_raw=159, firmware=[0x9086], connection_mode=0, connect_type='wired')
        original = dict(info=identity, uid_before='device-id', status_before=[1, 5, 6])
        raw = json.dumps(original)
        web.baseline_file().write_text(raw)
        current = dict(original, status_before=[2, 6, 7])
        with (
            patch.object(web, 'controller', side_effect=lambda: nullcontext(object())),
            patch.object(web, 'snapshot', side_effect=[current, dict(current, uid_before='other-id')]),
        ):
            for matches in (True, False):
                self.assertEqual(self.post('check')[0], 200)
                self.server.app.thread.join(2)
                status = self.post('status')[1]
                diff = status['baseline_diff']
                self.assertEqual((diff['matches'], diff['uuid_matches']), (matches, matches))
                self.assertEqual(diff['current_config'], [2, 6, 7])
                self.assertNotIn('device-id', json.dumps(status))
                self.assertNotIn('other-id', json.dumps(status))
        self.assertEqual(web.baseline_file().read_text(), raw)

    def test_validate_checks_launch_settings_without_saving(self):
        good = dict(web.DEFAULTS, gain=.21)
        missing = dict(good, mode='dsp', dsp=dict(good['dsp'], engine='custom'))
        with patch.object(web, 'controller') as controller, patch.object(web, 'play') as play:
            self.assertEqual(self.post('validate', good)[0], 200)
            self.assertEqual(self.post('validate', dict(good, gain=2))[0], 400)
            status, error = self.post('validate', missing)
            self.assertEqual(status, 400)
            self.assertIn('缺少本地 HPSS 预设', error['error'])
            play.assert_not_called()
            controller.assert_not_called()
        self.assertFalse(self.server.app.settings.exists())
        self.assertEqual(self.post('status')[1]['settings'], web.DEFAULTS)

    def test_access(self):
        for headers in ({'X-Token':'wrong'}, {'Origin':'https://example.com'}, {'Host':'other'}):
            self.assertEqual(self.post('selftest', **headers)[0], 403)
        self.assertIsNone(self.server.app.thread)
        self.assertEqual(self.post('status')[0], 200)

    def test_timing_opt_in_and_legacy_profiles(self):
        previous = dict(web.DEFAULTS)
        del previous['precise']
        self.assertFalse(web.validated(previous)['precise'])
        for mode in ('pcm', 'dsp'):
            current = web.validated(dict(previous, mode=mode, precise=True))
            self.assertTrue(web.playback_settings(current)['precise'])
        self.assertEqual(self.post('save', dict(previous, precise=1))[0], 400)

    def test_saved_settings(self):
        data = dict(web.DEFAULTS, triggers=True, transfer=2.5)
        self.assertEqual(self.post('save', data)[0], 200)
        for changes in (dict(gain=0), dict(transfer=5), dict(trigger_gain=True),
                        dict(triggers=1), dict(transfer=float('nan')), dict(exe='bad')):
            self.assertEqual(self.post('save', dict(data, **changes))[0], 400)
        self.assertEqual(web.Dashboard().status()['settings'], data)

    def test_local_presets_saved_and_checked_by_category(self):
        from win_hpss import DEFAULT_PRESETS, profile_paths, Renderer
        dsp = dict(web.DEFAULTS['dsp'], engine='custom')
        del dsp['presets']
        data = dict(web.DEFAULTS, mode='dsp', dsp=dsp)
        self.assertEqual(web.validated(data)['dsp']['presets'], DEFAULT_PRESETS)
        picks = dict(grip_dsp='hpss-rounded', trigger_dsp='hpss-vehicle', auto_gain='stable')
        data['dsp']['presets'] = picks
        self.assertEqual(self.post('save', data)[0], 200)
        saved = web.Dashboard().status()['settings']
        self.assertEqual(web.playback_settings(saved)['presets'], picks)
        self.assertNotIn('presets', web.playback_settings(dict(saved, mode='pcm')))
        self.assertEqual([p.name for p in profile_paths(picks)],
                         ['hpss-rounded.json', 'hpss-vehicle.json', 'stable.json'])
        with self.assertRaisesRegex(ValueError, 'stable.json'):
            Renderer('custom', presets=picks)
        for invalid in (None, {}, dict(picks, auto_gain='../stable'), dict(picks, grip_dsp='hpss-punch'),
                        dict(picks, trigger_dsp=[]), dict(picks, extra='unused')):
            data['dsp']['presets'] = invalid
            self.assertEqual(self.post('save', data)[0], 400)
        self.assertEqual(web.Dashboard().status()['settings'], saved)

    def test_catalog_detects_add_remove_and_ignores_unknown_files(self):
        from win_hpss import profile_paths
        grip = profile_paths()[0]
        grip.parent.mkdir(parents=True)
        (grip.parent/'other.json').touch()
        grip.touch()
        catalog = self.post('status')[1]['catalog']
        self.assertEqual([len(catalog[g]) for g in ('grip_dsp','trigger_dsp','auto_gain')], [5,3,3])
        self.assertEqual([o['id'] for o in catalog['grip_dsp'] if o['available']], ['hpss-balanced'])
        grip.unlink()
        self.assertFalse(self.post('status')[1]['catalog']['grip_dsp'][0]['available'])

    def test_spectral_modes_and_old_dsp_defaults(self):
        data = dict(web.DEFAULTS, mode='dsp', dsp=dict(web.DEFAULTS['dsp']))
        del data['dsp']['engine']
        self.assertEqual(web.validated(data)['dsp']['engine'], 'bass')
        for engine in ('hpss', 'custom'):
            data['dsp']['engine'] = engine
            self.assertEqual(self.post('save', data)[0], 200)
            self.assertEqual(web.playback_settings(web.Dashboard().status()['settings'])['engine'], engine)
        data['dsp']['engine'] = 'other'
        self.assertEqual(self.post('save', data)[0], 400)

    def test_dsp_migration_and_mode_isolation(self):
        old = dict(web.PCM_DEFAULTS, gain=.7, transfer=2)
        migrated = web.validated(old)
        self.assertEqual(web.playback_settings(migrated), old)
        audio = dict(migrated['dsp'], content='movie', gain=.2, mix='native_first', triggers=True)
        data = dict(migrated, mode='dsp', dsp=audio)
        self.assertEqual(self.post('save', data)[0], 200)
        stored = web.Dashboard().status()['settings']
        self.assertEqual(web.playback_settings(stored)['gain'], .2)
        self.assertEqual(web.playback_settings(dict(stored, mode='pcm')), old)
        for wrong in (dict(content='other'), dict(mix='unknown'), dict(transfer=7)):
            self.assertEqual(self.post('save', dict(data, dsp=dict(audio, **wrong)))[0], 400)

    def test_play_error_survives_another_action(self):
        app = self.server.app
        web.baseline_file().write_text('{}')
        with patch.object(web, 'play', side_effect=RuntimeError('反馈管道断开')):
            app.action('play', web.DEFAULTS)
            app.thread.join(2)
        app.action('save', web.DEFAULTS)
        self.assertEqual(app.status()['phase'], 'idle')
        self.assertEqual(app.status()['last_play'], dict(error=True, message='反馈管道断开'))
        with patch.object(web, 'play'):
            app.action('play', web.DEFAULTS)
            app.thread.join(2)
        self.assertFalse(app.status()['last_play']['error'])

    def test_lifecycle(self):
        started = threading.Event()
        received = {}
        def fake_play(exe, stop, publish, reconnect, **settings):
            received.update(settings)
            publish(phase='active', pcm=12)
            started.set()
            stop.wait(4)
        with patch.object(web, 'play', fake_play):
            settings = dict(web.DEFAULTS, triggers=True, transfer=3)
            self.assertEqual(self.post('play', settings)[0], 400)
            web.baseline_file().write_text('{}')
            self.assertEqual(self.post('play', settings)[0], 200)
            self.assertTrue(started.wait(1))
            self.assertEqual(received, web.playback_settings(settings))
            self.assertEqual(self.post('status')[1]['pcm'], 12)
            for a in ('check', 'save', 'play', 'baseline'):
                self.assertEqual(self.post(a, settings)[0], 400)
            self.assertEqual(self.post('reconnect')[0], 200)
            self.assertTrue(self.server.app.reconnect.is_set())
            self.assertEqual(self.post('reconnect')[0], 400)
            self.assertEqual(self.post('stop')[0], 200)
            self.server.app.thread.join(2)
            self.assertEqual(self.post('status')[1]['phase'], 'idle')

    def test_shutdown_blocks_late_requests(self):
        app = self.server.app
        app.close()
        self.assertTrue(app.stop.is_set())
        self.assertEqual(self.post('selftest')[0], 400)
        self.assertIsNone(app.thread)

    def test_worker_start_failure_does_not_lock_dashboard(self):
        app = self.server.app
        with patch('threading.Thread.start', side_effect=RuntimeError('start failed')):
            with self.assertRaisesRegex(ValueError, '线程'):
                app.action('selftest')
        self.assertIsNone(app.thread)
        self.assertIsNone(app.status()['task'])
        self.assertEqual(self.post('save', web.DEFAULTS)[0], 200)

    def test_baseline_confidential_and_exclusive(self):
        with patch.object(web, 'controller'), patch.object(web, 'snapshot',
                return_value={'info':{'connect_type':'wired'},'uid_before':'secret-id'}):
            for phase in ('idle','error'):
                self.post('baseline')
                self.server.app.thread.join(2)
                data = self.post('status')[1]
                self.assertEqual(data['phase'], phase)
                self.assertNotIn('secret-id', str(data))
                self.assertTrue(data['baseline'])



@unittest.skipUnless(os.name == 'nt', 'Windows desktop API')
class TrayTests(unittest.TestCase):
    def setUp(self):
        import win_tray
        self.t = win_tray
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, LOCALAPPDATA=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.server = web.Server()
        self.addCleanup(self.server.server_close)

    def test_native_window_menu_and_restart(self):
        t = self.t
        with patch.object(t, 'notify', return_value=True) as notify, \
             patch.object(t, 'track', return_value=t.STOP), patch.object(os, 'startfile') as browser:
            with t.Tray(self.server).installed() as tray:
                self.assertFalse(tray.status()[1])
                self.assertTrue(tray.window and tray.icon.icon)
                self.assertNotEqual(tray.restart, 0)
                tray.handle(tray.window, t.CALLBACK, 1, 0x203)
                browser.assert_called_once_with(self.server.url)
                self.server.app.state.update(task='play', phase='active')
                tray.refresh()
                self.assertIn('PCM', tray.icon.tip)
                tray.handle(tray.window, tray.restart, 0, 0)
                self.assertTrue(tray.status()[1])
                tray.handle(tray.window, t.CALLBACK, 1, 0x205)
                self.assertTrue(self.server.app.stop.is_set())
                self.assertFalse(tray.status()[1])
                self.assertFalse(tray.done)
                tray.action(t.EXIT)
                web.run_tray(self.server, tray)
                self.assertTrue(tray.done)
            self.assertEqual([call.args[0] for call in notify.call_args_list],
                             [t.NIM_ADD, t.NIM_MODIFY, t.NIM_ADD, t.NIM_DELETE])

    def test_tray_ignores_invalid_inherited_stdout(self):
        from contextlib import nullcontext
        from unittest.mock import Mock
        broken = Mock()
        broken.write.side_effect = OSError(22, 'Invalid argument')
        def serve(*args):
            print('等待 Moonlight 反馈。', flush=True)
        with patch.object(web.sys, 'stdout', broken), patch.object(web.sys, 'argv', ['win_web.py', '--tray']), \
             patch.object(web, 'dashboard_owner', return_value=nullcontext(None)), \
             patch.object(web, 'serve', side_effect=serve) as start:
            web.main()
            start.assert_called_once_with(None, False, True)
            broken.write.assert_not_called()
            self.assertIs(web.sys.stdout, broken)

    def test_unavailable_shell_releases_class_and_uses_console(self):
        t = self.t
        with patch.object(t, 'notify', return_value=False), \
             patch.object(web.Server, 'serve_forever') as serve, patch.object(web, 'fallback_console') as fallback, \
             patch('builtins.print'):
            web.serve(None, True, True)
            fallback.assert_called_once()
            serve.assert_called_once()
        with patch.object(t, 'notify', return_value=True), t.Tray(self.server).installed():
            pass

    def test_exit_stops_active_worker(self):
        t = self.t
        started = threading.Event()
        stopped = threading.Event()
        def play(*args, stop, **kwargs):
            started.set()
            if stop.wait(5):
                stopped.set()
        with patch.object(t, 'notify', return_value=True), patch.object(web, 'play', play):
            with self.server, t.Tray(self.server).installed() as tray:
                web.baseline_file().write_text('{}')
                self.server.app.action('play', web.DEFAULTS)
                self.assertTrue(started.wait(1))
                tray.action(t.EXIT)
                web.run_tray(self.server, tray)
            self.assertTrue(stopped.is_set())
            self.assertFalse(self.server.app.thread.is_alive())


if __name__ == '__main__':
    unittest.main()
