# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic feedback, socket fixtures and lifecycle mocks; no virtual/HID devices."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import contextlib
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from socket_test_support import skip_if_sandbox_network_denied
from native_rumble import NativeRumbleFeed
from safety_limits import SAMPLE_CAP  # noqa: E402
from native_proxy import Effects, connect_feedback, ProxyProcess
from start_moonlight import build_command
import live_supervisor
import native_proxy


class Overlay(unittest.TestCase):
    def test_audio_and_native_are_added_not_fallback_and_capped(self):
        mixer = NativeRumbleFeed(mode='overlay', native_gain=.5)
        mixer.feed(b'{"left":255,"right":255}\n', 1.)
        audio = [(0.02, -0.02)] * 8
        out = mixer.mix(audio, 1.)
        self.assertNotEqual(out, audio)
        self.assertTrue(all(abs(v) <= .30 for pair in out for v in pair))
        mixer.mix([(.06, .06)] * 8, 1.)
        self.assertEqual(mixer.stats()['native_overlay_reports'], 2)
        self.assertIn('not official Fusion', mixer.stats()['policy'])

    def test_zero_native_gain_preserves_audio(self):
        mixer = NativeRumbleFeed(mode='overlay', native_gain=0)
        mixer.feed(b'{"left":255,"right":255}\n', 1.)
        self.assertEqual(mixer.mix([(.02, -.02)] * 8, 1.), [(.02, -.02)] * 8)

    def test_eof_releases_immediately_and_rejects_late_events(self):
        mixer = NativeRumbleFeed(mode='overlay')
        mixer.feed(b'{"left":255,"right":255}\n', 1.)
        mixer.disconnect()
        mixer.feed(b'{"left":255,"right":255}\n', 1.01)
        self.assertEqual(mixer.mix([(0., 0.)] * 8, 1.01), [(0., 0.)] * 8)
        with self.assertRaises(OSError): mixer.pressure_sample(1.01)

    def test_timestamp_prevents_replaying_old_buffered_feedback(self):
        mixer = NativeRumbleFeed(mode='overlay')
        for stamp in (1000000000, 4000000000):
            mixer.feed((json.dumps({'left':255, 'right':255, 'monotonic_ns':stamp})+'\n').encode(), 3.)
        self.assertEqual(mixer.rumble.updates, 0)
        self.assertEqual(mixer.stale_lines, 2)
        event = dict(left=100, right=50, monotonic_ns=3000000000, left_pressure=64, right_pressure=128)
        mixer.feed((json.dumps(event)+'\n').encode(), 3.)
        self.assertEqual(mixer.pressure_sample(3.), (64,128))
        with self.assertRaises(OSError): mixer.pressure_sample(3.3)

    def test_effect_delay_repeat_stop_and_gain(self):
        effects=Effects(); effects.upload(0,65535,32768,100,50)
        effects.play(0,2,1.)
        self.assertEqual(effects.sample(1.01),(0,0))
        self.assertEqual(effects.sample(1.07),(255,128))
        self.assertEqual(effects.sample(1.17),(0,0))
        self.assertEqual(effects.sample(1.24),(255,128))
        self.assertEqual(effects.sample(1.31),(0,0))
        effects.play(0,1,2.); effects.gain=0
        self.assertEqual(effects.sample(2.07),(0,0))
        effects.play(0,0,2.1); self.assertEqual(effects.active,{})
        effects.erase(0);self.assertEqual(effects.effects,{})

    def test_effects_mix_bound_and_zero_length_stops(self):
        effects=Effects()
        for key in (0,1):effects.upload(key,65535,65535,0,0);effects.play(key,1,1.)
        self.assertEqual(effects.sample(100.),(255,255))
        for key in (0,1):effects.play(key,0,100.)
        self.assertEqual(effects.sample(100.1),(0,0))
        with self.assertRaises(ValueError):effects.upload(16,0,0,1,0)

    def test_socket_regular_file_refused_before_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'not-socket';path.write_text('x')
            with self.assertRaises(ValueError):connect_feedback(path)

    def test_profile_switch_and_native_gain_validation(self):
        profile=dict(schema=1,kind='experimental-audio-only-grip-profile',sample_cap=SAMPLE_CAP,
                     native_rumble_mix=False,voice_suppression=False,gain=.3,name='fixture',default_seconds=10,
                     preset=__file__,auto_gain=__file__,baseline=__file__,playback_application_name='Moonlight')
        nodes=[{'app':'Moonlight','serial':1}]
        self.assertNotIn('--native-rumble-mode',build_command(profile,nodes))
        profile.update(native_rumble_mode='overlay',native_rumble_gain=.4)
        with self.assertRaisesRegex(ValueError,'暂不可用'):
            build_command(profile,nodes)
        for changes in ({'native_rumble_gain':True},{'native_rumble_gain':2},{'grip_output':False}):
            with self.assertRaises(ValueError):build_command(dict(profile,**changes),nodes)

    def test_supervisor_always_closes_only_own_proxy(self):
        args=SimpleNamespace(run=True)
        record=Mock(path=Path('/tmp'))
        worker=live_supervisor.Supervisor(args,SimpleNamespace(effective={}),record)
        proxy=Mock()
        def fail(_):worker.native_proxy=proxy;raise RuntimeError('fixture failure')
        with patch.object(worker,'_run',side_effect=fail):
            with self.assertRaises(RuntimeError):worker.run()
        proxy.close.assert_called_once()
        record.event.assert_called_with('native_proxy_closed',physical_ff_forwarded=False)

    def test_invalid_configuration_cannot_create_proxy(self):
        worker=live_supervisor.Supervisor(SimpleNamespace(run=False),
            SimpleNamespace(effective={'native_rumble_mode':'overlay'}),Mock())
        with patch('live_supervisor.ProxyProcess') as create:
            with self.assertRaises(ValueError):worker.run()
        create.assert_not_called()

    def test_virtual_creation_failure_ungrabs_input_and_never_writes_physical_ff(self):
        physical = Mock()
        physical.capabilities.return_value = {1:[304], 3:[]}
        evdev = SimpleNamespace(InputDevice=Mock(return_value=physical),
            UInput=Mock(side_effect=OSError('fixture uinput failed')),
            ecodes=SimpleNamespace(BTN_GAMEPAD=304, EV_KEY=1, EV_ABS=3, EV_FF=21,
                                  FF_RUMBLE=80, FF_GAIN=96, BUS_VIRTUAL=6))
        with patch.dict(sys.modules, {'evdev':evdev}), \
             patch('native_proxy.require_overlay_available'), \
             patch('pressure_input.physical_input_node',return_value=Path('/fixture/event')):
            with self.assertRaisesRegex(OSError,'uinput failed'):
                native_proxy.serve(Path('/fixture/socket'),lambda:False)
        physical.grab.assert_called_once()
        physical.ungrab.assert_called_once()
        physical.close.assert_called_once()
        physical.write.assert_not_called()
        physical.upload_effect.assert_not_called()

    def test_input_proxy_closes_on_dropped_events(self):
        ec=SimpleNamespace(EV_KEY=1,EV_ABS=3,EV_FF=21,EV_SYN=0,SYN_DROPPED=3,SYN_REPORT=0,
                           BTN_GAMEPAD=304,FF_RUMBLE=80,FF_GAIN=96,BUS_VIRTUAL=6)
        physical=Mock(fd=71,path='/fixture/event')
        physical.capabilities.return_value={ec.EV_KEY:[ec.BTN_GAMEPAD], ec.EV_ABS:[]}
        physical.active_keys.return_value=[]
        physical.read.return_value=[SimpleNamespace(type=ec.EV_SYN,code=ec.SYN_DROPPED)]
        virtual=Mock(fd=72)
        fake=SimpleNamespace(InputDevice=Mock(return_value=physical),UInput=Mock(return_value=virtual),ecodes=ec)
        with tempfile.TemporaryDirectory() as directory, \
             patch('native_proxy.require_overlay_available'), \
             patch.dict(sys.modules,{'evdev':fake}), \
             patch('pressure_input.physical_input_node',return_value=Path('/fixture/event')), \
             patch('native_proxy.select.select',return_value=([71],[],[])), \
             patch('builtins.print'):
            try:
                native_proxy.serve(Path(directory)/'feedback.sock',lambda:False)
            except PermissionError as exc:
                skip_if_sandbox_network_denied(self, exc, 'select on virtual input fixture')
            except OSError as exc:
                self.assertRegex(str(exc),'lost events')
            else:
                self.fail('dropped input events must abort the proxy')
        physical.ungrab.assert_called_once()
        physical.close.assert_called_once()
        virtual.close.assert_called_once()
        physical.write.assert_not_called()

    def test_supervisor_keeps_one_proxy_across_cycles_and_passes_private_socket(self):
        from session_record import SessionRecord, identifier
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); baseline=root/'baseline.json'
            baseline.write_text(json.dumps({'status_before':[1], 'ram': {'6': {'hex': '00'}}}))
            config=SimpleNamespace(path=baseline,profile={},effective={'native_rumble_mode':'overlay',
                'baseline':str(baseline)},files={},check=Mock())
            args=SimpleNamespace(run=True,rumble_off=True,seconds=30,cycles=2,gap=0,max_wait=1,settle=0)
            record=SessionRecord(root,identifier('supervisor'),config,{})
            worker=live_supervisor.Supervisor(args,config,record,owner_fd=9,evidence_root=root)
            proxy=Mock(path=root/'private-feedback.sock',ready={'name':'fixture'})
            proxy.process.poll.return_value=None
            controller=Mock()
            controller.claim.return_value=contextlib.nullcontext()
            protocol=Mock();protocol.config_state.return_value=[1]
            def complete(command):
                self.assertIn('--native-rumble-socket',command)
                run_id=command[command.index('--run-id')+1]
                cycle=int(command[command.index('--cycle')+1])
                path=root/run_id;path.mkdir()
                (path/'result.json').write_text(json.dumps({'run_id':run_id,'supervisor_session_id':record.path.name,
                    'supervisor_cycle':cycle,'stop_reason':'duration_limit','cleanup_errors':[],
                    'ram_unchanged':True,'stream_start_monotonic_ns':cycle*1000000000,
                    'stream_end_monotonic_ns':cycle*1000000000+100000000}))
                return 0
            with patch('controller_selection.open_verified_controller',return_value=contextlib.nullcontext(controller)), \
                 patch('live_supervisor.require_overlay_available'), \
                 patch('live_supervisor.device_present', return_value=True), \
                 patch('grip_probe.read_ram_verified'), patch('readonly_snapshot.ReadOnly'), \
                 patch('flydigi.gpa6.Protocol',return_value=protocol), \
                 patch('live_supervisor.ProxyProcess',return_value=proxy) as create, \
                 patch('live_supervisor.playback_nodes',return_value=[]), \
                 patch('live_supervisor.build_command',side_effect=lambda *a:['fixture']), \
                 patch.object(worker,'run_child',side_effect=complete), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(worker.run(),('cycle_limit',0))
            create.assert_called_once()
            proxy.close.assert_called_once()

    def test_disabled_proxy_refuses_before_open_or_grab(self):
        with patch('pressure_input.physical_input_node') as lookup:
            with self.assertRaisesRegex(ValueError,'暂不可用'):
                native_proxy.serve(Path('/fixture/socket'),lambda:False)
        lookup.assert_not_called()


if __name__=='__main__':unittest.main()
