# SPDX-License-Identifier: GPL-3.0-or-later
"""Runtime control via harmless Python fixtures; never runs the real renderer."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from settings_ui import ProfileStore
from safety_limits import SAMPLE_CAP  # noqa: E402
from runtime_manager import RuntimeManager, RuntimeConflict, pcm_live_state, find_moonlight_clients
from output_owner import output_lease, OutputBusy, owner_busy


class Runtime(unittest.TestCase):
    def test_discovery_identifies_replaced_running_binary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / 'moonlight'; binary.write_bytes(b'new')
            entry = root / 'proc' / '100'; entry.mkdir(parents=True)
            (entry / 'exe').symlink_to(str(binary) + ' (deleted)')
            (entry / 'environ').write_bytes(b'XHAPTICS_FEEDBACK_SOCKET=/tmp/current\0')
            clients = find_moonlight_clients(binary, 'env XHAPTICS_FEEDBACK_SOCKET=/tmp/current moonlight', root / 'proc')
            self.assertEqual(clients, [{'pid': 100, 'current_session': False, 'needs_restart': True}])

    def test_observer_toggle_requires_current_pcm_session(self):
        from unittest.mock import Mock
        session = 'supervisor-fixture'
        directory = self.root / 'evidence' / session
        directory.mkdir(parents=True)
        self.manager.child = Mock(); self.manager.child.poll.return_value = None
        self.manager.metadata = {'session_id': session, 'grip_source': 'pcm', 'started_monotonic': time.monotonic()}
        try:
            with self.assertRaises(RuntimeConflict):
                self.manager.set_observer({'session_id': 'old', 'enabled': True})
            self.assertTrue(self.manager.set_observer({'session_id': session, 'enabled': True})['observer_enabled'])
            self.assertTrue((directory / 'observer-enabled').exists())
            self.assertFalse(self.manager.set_observer({'session_id': session, 'enabled': False})['observer_enabled'])
            self.assertFalse((directory / 'observer-enabled').exists())
        finally:
            self.manager.child = None
    def test_find_external_moonlight_and_match_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); binary = root / 'moonlight'; binary.write_bytes(b'fixture')
            proc = root / 'proc'; proc.mkdir()
            for pid, socket in ((100, '/tmp/current'), (101, '/tmp/old')):
                entry = proc / str(pid); entry.mkdir(); (entry / 'exe').symlink_to(binary)
                (entry / 'environ').write_bytes(('XHAPTICS_FEEDBACK_SOCKET=' + socket + '\0XHAPTICS_FEEDBACK_PLAYER=0\0').encode())
            command = 'env XHAPTICS_FEEDBACK_SOCKET=/tmp/current XHAPTICS_FEEDBACK_PLAYER=0 moonlight'
            clients = sorted(find_moonlight_clients(binary, command, proc), key=lambda x: x['pid'])
            self.assertEqual(clients, [{'pid': 100, 'current_session': True}, {'pid': 101, 'current_session': False}])
            self.assertFalse(any(c['current_session'] for c in find_moonlight_clients(binary, None, proc)))

    def test_pcm_live_states_refuse_stale_or_wrong_cycle_and_recover(self):
        now=10_000_000_000
        sample={'session_id':'s','cycle':2,'sample_monotonic_ns':now,
                'last_accepted_monotonic_ns':None,'accepted':0,'rejected':0,'underruns':0}
        self.assertEqual(pcm_live_state(sample,'s',2,now)['state'],'waiting')
        sample.update(last_accepted_monotonic_ns=now,last_packet_nonzero=False,accepted=1)
        self.assertEqual(pcm_live_state(sample,'s',2,now)['state'],'receiving_zero')
        sample['last_packet_nonzero']=True
        self.assertEqual(pcm_live_state(sample,'s',2,now)['state'],'receiving_nonzero')
        self.assertEqual(pcm_live_state(sample,'s',2,now+600_000_000)['state'],'interrupted')
        self.assertEqual(pcm_live_state(sample,'s',2,now+4_000_000_000)['state'],'unavailable')
        self.assertEqual(pcm_live_state(sample,'s',3,now)['state'],'unavailable')
        sample['sample_monotonic_ns']=now+700_000_000
        sample['last_accepted_monotonic_ns']=now+700_000_000
        self.assertEqual(pcm_live_state(sample,'s',2,now+700_000_000)['state'],'receiving_nonzero')

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        (self.root/'profiles').mkdir()
        profile={'schema':1,'kind':'experimental-audio-only-grip-profile','name':'offline runtime fixture',
                 'playback_application_name':'Moonlight','sample_cap':SAMPLE_CAP,'native_rumble_mix':False,
                 'voice_suppression':False,'gain':.3,'default_seconds':10}
        for key in ('preset','auto_gain','baseline'):
            resource=self.root/(key+'.json');resource.write_text('{}');profile[key]=str(resource)
        (self.root/'profiles/base.json').write_text(json.dumps(profile))
        self.store=ProfileStore(self.root);self.lease=self.root/'owner.lock'
        self.manager=RuntimeManager(self.store,lease_path=self.lease)
        self.ready=self.root/'ready';self.received=self.root/'received';self.finish=self.root/'finish'
        self.request={'id':'base.json','expected_revision':self.store.load('base.json')[1],'rumble_off':True}
        self.script='''import os,select,signal,sys,time
from pathlib import Path
ready,received,finish=map(Path,sys.argv[1:4]);fd=int(sys.argv[4])
def stop(sig,frame):
 received.write_text('SIGTERM')
 deadline=time.monotonic()+2
 while not finish.exists() and time.monotonic()<deadline:time.sleep(.01)
 raise SystemExit(0)
signal.signal(signal.SIGTERM,stop)
ready.write_text('ready')
deadline=time.monotonic()+5
while time.monotonic()<deadline:
 if select.select([fd],[],[],.1)[0]:
  os.read(fd,1);received.write_text('pipe EOF');break
'''

    def tearDown(self):
        self.finish.touch();self.manager.close();self.tmp.cleanup()

    def command(self,*args):
        return [sys.executable,'-c',self.script,str(self.ready),str(self.received),str(self.finish),str(args[-1])]

    def wait_file(self,path):
        deadline=time.monotonic()+3
        while not path.exists() and time.monotonic()<deadline:time.sleep(.01)
        self.assertTrue(path.exists())

    def start_fixture(self):
        with patch.object(self.manager,'_command',side_effect=self.command):
            state=self.manager.start(self.request)
        self.wait_file(self.ready)
        return state

    def test_explicit_confirmation_revision_and_caps_before_spawn(self):
        with patch('runtime_manager.subprocess.Popen') as spawn:
            for request in ({},dict(self.request,rumble_off=False),dict(self.request,rumble_off='true'),
                            dict(self.request,expected_revision='stale'),dict(self.request,id='../outside.json')):
                with self.assertRaises(ValueError):self.manager.start(request)
            profile,_=self.store.load('base.json');profile['sample_cap']=.2
            (self.root/'profiles/base.json').write_text(json.dumps(profile))
            request=dict(self.request,expected_revision=self.store.load('base.json')[1])
            with self.assertRaises(ValueError):self.manager.start(request)
            spawn.assert_not_called()
        self.assertFalse(self.lease.exists())

    def test_default_command_is_fixed_bounded_supervisor_with_lifecycle(self):
        command=self.manager._command('base.json','revision','session',10,11)
        self.assertEqual(command[1],str(self.root/'tools/live_supervisor.py'))
        for flag,value in (('--seconds','30'),('--cycles','0'),('--owner-fd','10'),('--lifecycle-fd','11'),('--profile-revision','revision')):
            self.assertEqual(command[command.index(flag)+1],value)
        self.assertIn('--run',command);self.assertIn('--rumble-off',command)

    def test_managed_pcm_supervisor_explicitly_uses_forwarded_transport(self):
        command=self.manager._command('base.json','revision','session',10,11,'/tmp/private/feed.sock')
        self.assertNotIn('--pcm-forwarded',command)
        self.assertEqual(command[command.index('--gap')+1],'0')

    def test_dsp_native_command_uses_moonlight_socket_without_pcm_source(self):
        command=self.manager._command('base.json','revision','session',10,11,'/tmp/native.sock',moonlight_rumble=True)
        self.assertIn('--moonlight-rumble-socket',command)
        self.assertNotIn('--grip-source',command)
        self.assertNotIn('--pcm-forwarded',command)

    def test_pcm_observer_command_is_continuous_and_forward_only(self):
        with patch('runtime_manager.subprocess.Popen') as spawn:
            self.manager._start_pcm_observer('/tmp/private/feed.sock',self.root/'ready-file')
        command=spawn.call_args.args[0]
        self.assertIn('--continuous-pcm',command)
        self.assertIn('--forward-pcm',command)
        self.assertIn('--pcm-observation',command)
        self.assertEqual(command[command.index('--seconds')+1],'3600')

    def test_pcm_socket_readiness_gate_uses_existing_consumer_binding(self):
        import socket
        private=self.root/'pcm-private';private.mkdir(mode=0o700)
        path=private/'consumer.sock'
        sock=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
        try:
            class Child:
                def poll(self):return None
            child=Child()
            with self.assertRaises(RuntimeConflict):
                self.manager._wait_pcm_socket(child,str(path),timeout=.03)
            sock.bind(str(path));os.chmod(path,0o600)
            self.assertTrue(self.manager._wait_pcm_socket(child,str(path),timeout=.03))
        finally:
            sock.close()

    def test_pcm_full_start_and_observer_exit_releases_lease(self):
        import socket
        import subprocess
        private=self.root/'pcm';private.mkdir(mode=0o700)
        pcm_socket=str(private/'consumer.sock')
        sockets=[];observers=[]
        def command(*args):
            # Harmless supervisor stand-in: bind its socket before reporting ready.
            script="import socket,signal,time,sys; s=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM); s.bind(sys.argv[1]); signal.signal(signal.SIGTERM,lambda *_:sys.exit(0)); time.sleep(20)"
            return [sys.executable,'-c',script,pcm_socket]
        def observer(path,ready):
            self.assertTrue(Path(path).exists())
            sock=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
            endpoint=private/'observer.sock';sock.bind(str(endpoint));sockets.append(sock)
            ready.write_text(str(endpoint))
            proc=subprocess.Popen([sys.executable,'-c','import time; time.sleep(.2)'])
            observers.append(proc)
            return proc
        request=dict(self.request,grip_source='pcm',pcm_confirmed=True,pcm_socket=pcm_socket)
        try:
            with patch.object(self.manager,'_command',side_effect=command), patch.object(self.manager,'_start_pcm_observer',side_effect=observer):
                state=self.manager.start(request)
            self.assertTrue(state['active'])
            self.assertIn(pcm_socket,state['pcm_client_command'])
            self.assertFalse(observers)
            self.manager.stop({'session_id':state['session_id']})
            self.assertTrue(owner_busy(self.lease))
            self.assertTrue(self.manager.finished.wait(5))
            final=self.manager.status()
            self.assertEqual(final['phase'],'stopped')
            self.assertNotIn('pcm_client_command',final)
            self.assertFalse(owner_busy(self.lease))
        finally:
            for sock in sockets:sock.close()

    def test_status_projects_recovery_without_changing_session(self):
        from session_record import identifier
        from unittest.mock import Mock
        session_id = identifier('supervisor')
        session = self.root / 'evidence' / session_id
        session.mkdir(parents=True)
        (session / 'summary.json').write_text(json.dumps({'session_id': session_id, 'phase': 'pcm_scheduler_retry'}))
        self.manager.metadata = {'session_id': session_id, 'started_monotonic': __import__('time').monotonic()}
        self.manager.phase = 'running'
        self.manager.child = Mock()
        self.manager.child.poll.return_value = None
        try:
            state = self.manager.status()
            self.assertEqual(state['phase'], 'recovering')
            self.assertTrue(state['active'])
            self.assertEqual(state['session_id'], session_id)
        finally:
            self.manager.child = None

    def test_consumer_status_available_without_observer(self):
        import time
        from session_record import identifier
        from unittest.mock import Mock
        session_id = identifier('supervisor')
        directory = self.root / 'evidence' / session_id
        directory.mkdir(parents=True)
        now = time.monotonic_ns()
        (directory / 'summary.json').write_text(json.dumps({'session_id':session_id, 'latest_cycle':1}))
        (directory / 'pcm-live.json').write_text(json.dumps({'session_id':session_id, 'cycle':1,
            'sample_monotonic_ns':now, 'last_accepted_monotonic_ns':now,
            'last_packet_nonzero':True, 'accepted':1}))
        self.manager.metadata = {'session_id':session_id, 'grip_source':'pcm',
                                 'observer_enabled':False, 'started_monotonic':time.monotonic()}
        self.manager.child = Mock()
        self.manager.child.poll.return_value = None
        try:
            state = self.manager.status()
            self.assertEqual(state['pcm_live']['state'], 'receiving_nonzero')
            self.assertFalse(state['observer_enabled'])
        finally:
            self.manager.child = None

    def test_status_surfaces_only_own_cycle_error_and_caches_result(self):
        from session_record import identifier
        session_id=identifier('supervisor');run_id=identifier('live-grip')
        session=self.root/'evidence'/session_id;session.mkdir(parents=True)
        run=self.root/'evidence'/run_id;run.mkdir()
        summary={'session_id':session_id,'latest_run_id':run_id,'latest_cycle':1}
        (session/'summary.json').write_text(json.dumps(summary))
        result={'run_id':run_id,'supervisor_session_id':session_id,'supervisor_cycle':1,
                'error':'Device state changed (configuration state); output refused',
                'device_preflight':{'uuid_matches':True}}
        (run/'result.json').write_text(json.dumps(result))
        self.manager.metadata={'session_id':session_id}
        state=self.manager.status()
        self.assertEqual(state['latest_cycle_result']['error'],result['error'])
        with patch('runtime_manager.cycle_result',side_effect=AssertionError('cached')):
            self.assertEqual(self.manager.status()['latest_cycle_result']['error'],result['error'])
        # Another session's result is never attached to this UI session.
        self.manager.result_cache=None
        result['supervisor_session_id']=identifier('supervisor')
        (run/'result.json').write_text(json.dumps(result))
        self.assertNotIn('latest_cycle_result',self.manager.status())

    def test_start_stop_waits_for_cleanup_and_releases_lease(self):
        state=self.start_fixture()
        self.assertTrue(state['active']);self.assertTrue(owner_busy(self.lease))
        with self.assertRaises(RuntimeConflict):self.manager.start(self.request)
        with self.assertRaises(RuntimeConflict):self.manager.stop({'session_id':'unrelated'})
        stopping=self.manager.stop({'session_id':state['session_id']})
        self.wait_file(self.received)
        self.assertEqual(stopping['phase'],'stopping')
        self.assertTrue(owner_busy(self.lease))
        with self.assertRaises(RuntimeConflict):self.manager.start(self.request)
        self.finish.touch();self.assertTrue(self.manager.finished.wait(3))
        done=self.manager.status();self.assertFalse(done['active']);self.assertEqual(done['returncode'],0)
        self.assertFalse(owner_busy(self.lease))
        self.assertEqual(self.manager.stop({'session_id':state['session_id']})['phase'],'stopped')

    def test_stopped_manager_can_start_a_new_session(self):
        first=self.start_fixture()
        self.manager.stop({'session_id':first['session_id']});self.wait_file(self.received)
        self.finish.touch();self.assertTrue(self.manager.finished.wait(3))
        self.assertFalse(self.manager.status()['active']);self.assertFalse(owner_busy(self.lease))
        for path in (self.ready,self.received,self.finish):
            if path.exists():path.unlink()
        second=self.start_fixture()
        self.assertTrue(second['active']);self.assertNotEqual(second['session_id'],first['session_id'])
        self.manager.stop({'session_id':second['session_id']});self.wait_file(self.received)
        self.finish.touch();self.assertTrue(self.manager.finished.wait(3))

    def test_system_source_profile_is_rejected_before_launch(self):
        profile, _ = self.store.load('base.json')
        profile.update(audio_source_mode='system', audio_node_name='fixture-speakers',
                       audio_target_serial=0, playback_application_name='Player')
        (self.root/'profiles/base.json').write_text(json.dumps(profile))
        self.request['expected_revision'] = self.store.load('base.json')[1]
        with patch('runtime_manager.subprocess.Popen') as spawn:
            with self.assertRaises(ValueError):
                self.manager.start(self.request)
            spawn.assert_not_called()
        self.assertFalse(owner_busy(self.lease))

    def test_external_owner_is_not_adopted_or_signalled(self):
        with output_lease(True,path=self.lease),patch('runtime_manager.subprocess.Popen') as spawn:
            self.assertEqual(self.manager.status()['phase'],'external_busy')
            with self.assertRaises(OutputBusy):self.manager.start(self.request)
            with self.assertRaises(RuntimeConflict):self.manager.stop({'session_id':'external'})
            spawn.assert_not_called()
        self.assertFalse(self.manager.status()['active'])

    def test_native_overlay_requires_extra_confirmation_before_launch(self):
        profile, _ = self.store.load('base.json')
        profile.update(native_rumble_mode='overlay', native_rumble_gain=.5, grip_output=True)
        (self.root/'profiles/base.json').write_text(json.dumps(profile))
        self.request['expected_revision'] = self.store.load('base.json')[1]
        with patch('runtime_manager.subprocess.Popen') as spawn:
            with self.assertRaisesRegex(ValueError, '虚拟手柄'):
                self.manager.start(self.request)
            spawn.assert_not_called()
        self.assertFalse(owner_busy(self.lease))

    def test_launch_failure_releases_resources(self):
        with patch('runtime_manager.subprocess.Popen',side_effect=OSError('fixture launch failed')):
            with self.assertRaises(OSError):self.manager.start(self.request)
        self.assertFalse(owner_busy(self.lease));self.assertTrue(self.manager.finished.is_set())
        self.assertFalse(self.manager.status()['active'])

    def test_close_stops_only_own_child_and_waits(self):
        self.start_fixture();self.finish.touch();self.manager.close()
        self.assertEqual(self.received.read_text(),'SIGTERM')
        self.assertFalse(self.manager.status()['active']);self.assertFalse(owner_busy(self.lease))
        with self.assertRaises(RuntimeConflict):self.manager.start(self.request)

    def test_supervisor_log_rotates_on_large_output(self):
        script = (
            "import signal,sys,time\n"
            "stop=False\n"
            "def h(s,f):\n"
            " global stop\n"
            " stop=True\n"
            "signal.signal(signal.SIGTERM,h)\n"
            "out=sys.stdout.buffer\n"
            "while not stop:\n"
            " out.write(b'X'*4096); out.flush(); time.sleep(0.001)\n"
        )
        command = lambda *args: [sys.executable, '-c', script]
        with patch('runtime_manager.LOG_MAX_BYTES', 8192), patch('runtime_manager.LOG_BACKUPS', 2):
            with patch.object(self.manager, '_command', side_effect=command):
                state = self.manager.start(self.request)
            logdir = (self.root / state['log_path']).parent
            backup = logdir / 'supervisor.log.1'
            deadline = time.monotonic() + 3
            while not backup.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.manager.stop({'session_id': state['session_id']})
            self.assertTrue(self.manager.finished.wait(3))
        self.assertTrue(backup.exists())
        self.assertTrue((logdir / 'supervisor.log').exists())

    def test_open_moonlight_uses_only_current_session_generated_command(self):
        state=self.start_fixture()
        binary=self.root/'build/moonlight-vrr-compile/app/moonlight'
        binary.parent.mkdir(parents=True);binary.write_bytes(b'fixture')
        manifest=self.root/'evidence/moonlight-pcm-continuous-composite-20261210/build.json'
        manifest.parent.mkdir();manifest.write_text(json.dumps({'binary_sha256':__import__('hashlib').sha256(b'fixture').hexdigest()}))
        self.manager.metadata['pcm_client_command']='env TEST_FEEDBACK=1 /fixture/moonlight'
        with patch('runtime_manager.subprocess.Popen') as spawn:
            spawn.return_value.poll.return_value=None
            with self.assertRaises(RuntimeConflict):
                self.manager.open_moonlight({'session_id':'wrong'})
            spawn.assert_not_called()
            self.manager.open_moonlight({'session_id':state['session_id']})
            self.assertEqual(spawn.call_args.args[0],['env','TEST_FEEDBACK=1','/fixture/moonlight'])
            self.manager.open_moonlight({'session_id':state['session_id']})
            spawn.assert_called_once()
            self.manager.moonlight_client_command = 'old session command'
            with self.assertRaisesRegex(RuntimeConflict, '旧连接'):
                self.manager.open_moonlight({'session_id':state['session_id']})
            spawn.assert_called_once()
        self.manager.moonlight_client=None

    def test_running_configuration_metadata_is_immutable(self):
        initial=self.start_fixture()
        profile,_=self.store.load('base.json');profile['name']='edited later'
        (self.root/'profiles/base.json').write_text(json.dumps(profile))
        state=self.manager.status()
        self.assertEqual(state['profile_name'],'offline runtime fixture')
        self.assertEqual(state['profile_revision'],initial['profile_revision'])


if __name__ == '__main__':unittest.main()
