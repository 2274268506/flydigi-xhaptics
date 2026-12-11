# SPDX-License-Identifier: GPL-3.0-or-later
"""Session/orchestration fixtures only; no real game, capture or HID testing."""
import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
import signal
import os
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import live_supervisor as module
from safety_limits import SAMPLE_CAP  # noqa: E402
from session_record import Configuration,SessionRecord,identifier,cycle_result,validate_tags,recent_sessions
from output_owner import output_lease


class Sessions(unittest.TestCase):
    def test_recovery_window_expires_old_failures(self):
        window = module.RecoveryWindow()
        self.assertTrue(window.take(0))
        self.assertTrue(window.take(10))
        self.assertTrue(window.take(20))
        self.assertFalse(window.take(59))
        self.assertTrue(window.take(60))
        self.assertFalse(window.take(61))
        self.assertTrue(window.take(120))
        self.assertEqual(list(window.attempts), [120])

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.evidence=self.root/'evidence';self.evidence.mkdir()
        self.profile=self.root/'profile.json';self.profile.write_text('{}')
        self.config=SimpleNamespace(path=self.profile,profile={},effective={},files={},check=Mock())
        self.args=SimpleNamespace(run=False,rumble_off=False,seconds=30,cycles=2,gap=0,max_wait=0,settle=0)
        self.record=SessionRecord(self.evidence,identifier('supervisor'),self.config,{})
        self.worker=module.Supervisor(self.args,self.config,self.record,evidence_root=self.evidence)

    def tearDown(self):self.tmp.cleanup()

    def test_pcm_boundary_drain_is_bounded_and_reported_in_session(self):
        import socket
        left,right=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM)
        try:
            for _ in range(4):right.send(b'queued')
            first=module.drain_pcm_queue(left,limit=3)
            self.assertEqual(first['discarded_datagrams'],3)
            self.assertTrue(first['limit_reached'])
            second=module.drain_pcm_queue(left,limit=3)
            self.assertEqual(second['discarded_datagrams'],1)
            self.assertFalse(second['limit_reached'])
            self.record.pcm_queue_drained(1,first)
            self.record.pcm_queue_drained(2,second)
            summary=json.loads((self.record.path/'summary.json').read_text())
            self.assertEqual(summary['pcm_boundary_discarded_datagrams'],4)
            self.assertEqual(summary['pcm_boundary_drain_limit_hits'],1)
            events=[event for event in self.events() if event['event']=='pcm_queue_drained']
            self.assertEqual([event['cycle'] for event in events],[1,2])
            self.assertIn('not lost packets',events[0]['scope'])
        finally:
            left.close();right.close()

    def test_pcm_two_rounds_share_socket_and_reject_stale_input(self):
        import socket
        from haptic_pcm_record import HEADER
        from pcm_live_consumer import PcmLiveConsumer
        from runtime_manager import pcm_live_state
        from live_grip import pcm_status_snapshot

        private=self.root/'pcm';private.mkdir(mode=0o700)
        endpoint=private/'feed.sock'
        self.args.grip_source='pcm';self.args.pcm_socket=endpoint
        self.args.pcm_gain=.2;self.args.pcm_wait=2;self.args.pcm_forwarded=True
        sender=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
        identities=[];snapshots=[];self.finish=threading.Event()
        def round_child(command):
            cycle=int(command[command.index('--cycle')+1])
            fd=int(command[command.index('--pcm-socket-fd')+1])
            identities.append(endpoint.stat().st_ino)
            consumer=PcmLiveConsumer(endpoint,0,.2,socket_fd=fd)
            try:
                now=time.monotonic_ns()
                def send(stamp, sequence):
                    raw=HEADER.pack(b'XHPC',1,0,1,os.getpid(),sequence,1,stamp)+b'\x01\x00\x00\x00'
                    sender.sendto(raw,str(endpoint))
                send(now-1_000_000_000,cycle*2)
                send(time.monotonic_ns(),cycle*2+1)
                consumer.poll(timeout=1)
                self.assertEqual(consumer.stats['rejected'],1)
                self.assertEqual(consumer.stats['accepted'],1)
                snapshot=pcm_status_snapshot(consumer,self.record.path.name,cycle)
                snapshots.append(snapshot)
                self.assertEqual(pcm_live_state(snapshot,self.record.path.name,cycle)['state'],'receiving_nonzero')
                self.assertEqual(pcm_live_state(snapshot,self.record.path.name,cycle+1)['state'],'unavailable')
                if cycle == 2:self.worker.stop()
                return self.complete(command,stop_reason='signal' if cycle == 2 else 'duration_limit')
            except OSError as exc:
                raise AssertionError('round fixture socket failure: ' + repr(exc)) from exc
            finally:
                consumer.close()
        try:
            with patch.object(module,'build_pcm_command',side_effect=lambda *a,**k:['offline-fixture']), \
                 patch.object(self.worker,'run_child',side_effect=round_child), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.worker.run(),('signal',0))
            self.assertEqual(len(identities),2)
            self.assertEqual(identities[0],identities[1])
            self.assertEqual([sample['cycle'] for sample in snapshots],[1,2])
            self.assertFalse(endpoint.exists())
        finally:
            sender.close()

    def test_pcm_two_rounds_inherit_socket_across_real_child_processes(self):
        import socket
        from haptic_pcm_record import HEADER
        private=self.root/'pcm-process';private.mkdir(mode=0o700)
        endpoint=private/'feed.sock'
        self.args.grip_source='pcm';self.args.pcm_socket=endpoint
        self.args.pcm_gain=.2;self.args.pcm_wait=2;self.args.pcm_forwarded=True
        script=self.root/'consumer_fixture.py'
        tools=str(Path(module.__file__).resolve().parent)
        script.write_text('''import json, os, sys, time\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\nfrom pcm_live_consumer import PcmLiveConsumer\na=sys.argv\ndef val(flag): return a[a.index(flag)+1]\npath=val('--pcm-socket'); cycle=int(val('--cycle')); fd=int(val('--pcm-socket-fd'))\nc=PcmLiveConsumer(path,0,.2,socket_fd=fd)\nstart=time.monotonic_ns(); deadline=time.monotonic()+4\nwhile c.stats['accepted'] < 1 and time.monotonic()<deadline: c.poll(timeout=.05)\nend=time.monotonic_ns(); stats=dict(c.stats); inode=os.stat(path).st_ino; c.close()\nroot=Path(a[2]); run=val('--run-id'); out=root/run; out.mkdir()\nresult={'run_id':run,'supervisor_session_id':val('--session-id'),'supervisor_cycle':cycle,'cleanup_errors':[],'ram_unchanged':True,'stop_reason':'duration_limit','stream_start_monotonic_ns':start,'stream_end_monotonic_ns':end,'elapsed_ms':(end-start)/1e6,'fixture_inode':inode,'pcm_consumer':stats}\n(out/'result.json').write_text(json.dumps(result))\nsys.exit(0 if stats['accepted'] else 1)\n''')
        done=threading.Event();sender=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
        def send_packets():
            sequence=0
            while not done.wait(.01):
                sequence+=1
                stamp=time.monotonic_ns()
                raw=HEADER.pack(b'XHPC',1,0,1,os.getpid(),sequence,1,stamp)+b'\x01\x00\x00\x00'
                try:sender.sendto(raw,str(endpoint))
                except (FileNotFoundError,ConnectionRefusedError,BlockingIOError):pass
        thread=threading.Thread(target=send_packets,daemon=True);thread.start()
        try:
            with patch.object(module,'build_pcm_command',side_effect=lambda *a,**k:[sys.executable,str(script),tools,str(self.evidence),'--pcm-socket',str(endpoint)]), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.worker.run(),('cycle_limit',0))
            runs=[e['run_id'] for e in self.events() if e['event']=='cycle_started']
            self.assertEqual(len(runs),2)
            results=[json.loads((self.evidence/run/'result.json').read_text()) for run in runs]
            self.assertEqual(results[0]['fixture_inode'],results[1]['fixture_inode'])
            self.assertTrue(all(r['pcm_consumer']['accepted'] >= 1 for r in results))
            self.assertEqual([r['supervisor_cycle'] for r in results],[1,2])
            self.assertFalse(endpoint.exists())
            self.assertIsNone(self.worker.child)
        finally:
            done.set();thread.join(timeout=2);sender.close()

    def complete(self,command,**updates):
        run_id=command[command.index('--run-id')+1]
        session_id=command[command.index('--session-id')+1]
        cycle=int(command[command.index('--cycle')+1])
        start=1000000000+(cycle-1)*300000000
        result={'run_id':run_id,'supervisor_session_id':session_id,'supervisor_cycle':cycle,
                'cleanup_errors':[],'ram_unchanged':True,'stop_reason':'duration_limit',
                'stream_start_monotonic_ns':start,'stream_end_monotonic_ns':start+100000000,
                'elapsed_ms':100,'reports_sent':10,'nonzero_reports':5,**updates}
        path=self.evidence/run_id;path.mkdir()
        (path/'result.json').write_text(json.dumps(result))
        return 0 if not updates.get('error') else 1

    def run_fixture(self,child=None):
        with patch.object(module,'playback_nodes',return_value=[]), \
             patch.object(module,'build_command',side_effect=lambda *a:['offline-fixture']), \
             patch.object(self.worker,'run_child',side_effect=child or self.complete), \
             contextlib.redirect_stdout(io.StringIO()):
            reason,code=self.worker.run()
        self.record.finish(reason,code)
        return reason,code

    def events(self):return [json.loads(line) for line in (self.record.path/'events.jsonl').read_text().splitlines()]

    def test_two_cycles_exact_ownership_and_host_gap(self):
        self.assertEqual(self.run_fixture(),('cycle_limit',0))
        s=json.loads((self.record.path/'summary.json').read_text())
        self.assertEqual(s['cycles_recorded'],2)
        self.assertEqual(s['stream_loop_ms_sum'],200)
        self.assertEqual(s['max_stream_gap_ms'],200)
        self.assertEqual(s['stream_gap_samples'],1)
        events=self.events()
        self.assertEqual([e['sequence'] for e in events],list(range(1,len(events)+1)))
        self.assertEqual(events[-1]['event'],'session_finished')

    def test_foreign_or_missing_result_never_uses_newest_sibling(self):
        def unrelated(command):
            path=self.evidence/'live-grip-unrelated';path.mkdir()
            (path/'result.json').write_text(json.dumps({'cleanup_unavailable_device_lost':'removed'}))
            return 0
        self.assertEqual(self.run_fixture(unrelated),('missing_cycle_result',1))
        self.assertEqual(self.record.summary['cycles_missing_result'],1)
        def foreign(command):return self.complete(command,supervisor_session_id=identifier('supervisor'))
        self.assertEqual(self.run_fixture(foreign),('invalid_cycle_result',1))

    def test_initial_missing_controller_waits_before_launch_and_can_stop(self):
        self.args.run=True
        def lookup():
            self.worker.stop()
            return False
        with patch.object(module,'device_present',side_effect=lookup), patch.object(self.worker,'run_child') as launch:
            self.assertEqual(self.worker.run(),('signal',0))
        launch.assert_not_called()
        self.assertIn('waiting_device',[e['event'] for e in self.events()])

    def test_initial_missing_controller_resumes_after_reconnect(self):
        self.args.run=True;self.args.settle=0
        with patch.object(module,'device_present',side_effect=[False,True,True]):
            self.assertEqual(self.run_fixture(),('cycle_limit',0))
        self.assertEqual(self.record.summary['cycles_recorded'],2)
        self.assertIn('device_candidate_returned',[e['event'] for e in self.events()])

    def test_pcm_scheduler_retry_requires_verified_cleanup_and_has_limit(self):
        private=self.root/'retry-pcm';private.mkdir(mode=0o700)
        self.args.grip_source='pcm';self.args.pcm_socket=private/'feed.sock'
        self.args.pcm_gain=.2;self.args.pcm_wait=2;self.args.pcm_forwarded=True
        self.args.cycles=0
        def late(command):
            self.complete(command,stop_reason='scheduler_late')
            return 1
        with patch.object(module,'build_pcm_command',side_effect=lambda *a,**k:['fixture']),              patch.object(self.worker,'run_child',side_effect=late), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.worker.run(),('cycle_failed',1))
        self.assertEqual(self.record.summary['cycles_started'],4)
        self.assertEqual(len([e for e in self.events() if e['event']=='pcm_scheduler_retry']),3)
        self.assertFalse(self.args.pcm_socket.exists())

    def test_stop_during_recovery_does_not_launch_another_consumer(self):
        private = self.root / 'stop-recovery'; private.mkdir(mode=0o700)
        self.args.grip_source = 'pcm'; self.args.pcm_socket = private / 'feed.sock'
        self.args.pcm_gain = .2; self.args.pcm_wait = 2; self.args.pcm_forwarded = True
        self.args.cycles = 0
        original_event = self.record.event
        def observe(name, **fields):
            original_event(name, **fields)
            if name == 'pcm_scheduler_retry':
                events = self.events()
                self.assertEqual(events[-2]['event'], 'cycle_finished')
                summary = json.loads((self.record.path / 'summary.json').read_text())
                self.assertEqual(summary['phase'], 'pcm_scheduler_retry')
                self.worker.stop()
        def late(command):
            self.complete(command, stop_reason='scheduler_late')
            return 1
        with patch.object(module, 'build_pcm_command', return_value=['fixture']), \
             patch.object(self.worker, 'run_child', side_effect=late) as launch, \
             patch.object(self.record, 'event', side_effect=observe), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.worker.run(), ('signal', 0))
        self.assertEqual(launch.call_count, 1)
        self.assertFalse(self.args.pcm_socket.exists())

    def test_input_failures_are_not_normal_cycles_without_error_text(self):
        for reason in ('native_proxy_lost', 'renderer_eof', 'trigger_renderer_eof',
                       'audio_stalled', 'trigger_audio_stalled'):
            with self.subTest(reason=reason):
                result = {'stop_reason': reason, 'cleanup_errors': [], 'ram_unchanged': True}
                self.assertEqual(module.cycle_decision(0, result, False, True), 'stop')
                self.assertEqual(module.cycle_decision(0, result, True, True), 'stop')
        self.assertEqual(module.cycle_decision(0, {'stop_reason':'duration_limit',
                         'cleanup_errors':[], 'ram_unchanged':True}, False, True), 'continue')

    def test_stop_before_admission_is_normal_without_claiming_ram_verified(self):
        result={'stop_reason':'signal_before_output','device_admitted':False,
                'ram_unchanged':None,'cleanup_errors':[]}
        self.assertEqual(module.cycle_decision(0,result,True,True),'signal')
        self.assertEqual(module.cycle_decision(0,result,False,True),'stop')
        result['error']='identity mismatch'
        self.assertEqual(module.cycle_decision(1,result,True,True),'stop')

    def test_pcm_scheduler_does_not_restart_failed_cleanup(self):
        private = self.root / 'unsafe-retry'; private.mkdir(mode=0o700)
        self.args.grip_source = 'pcm'; self.args.pcm_socket = private / 'feed.sock'
        self.args.pcm_gain = .2; self.args.pcm_wait = 2; self.args.pcm_forwarded = True
        def late(command):
            return self.complete(command, stop_reason='scheduler_late', cleanup_errors=['RAM changed'])
        with patch.object(module, 'build_pcm_command', return_value=['fixture']), \
             patch.object(self.worker, 'run_child', side_effect=late), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.worker.run(), ('cycle_failed', 1))
        self.assertEqual(self.record.summary['cycles_started'], 1)
        self.assertFalse(any(e['event'] == 'pcm_scheduler_retry' for e in self.events()))

    def test_identity_change_beats_device_loss_and_stops(self):
        self.assertEqual(module.classify_cycle({'error_code':'device_identity_changed',
                                               'error':'translated message',
                                               'cleanup_unavailable_device_lost':'disconnected'}), 'stop')
        def fail(command):
            return self.complete(command,error='RAM differs from baseline',cleanup_unavailable_device_lost='No such device')
        with patch.object(module,'device_present') as lookup:
            self.assertEqual(self.run_fixture(fail),('cycle_failed',1))
        lookup.assert_not_called()

    def test_device_loss_then_reconnect_records_retry_without_replay(self):
        def child(command):
            if command[command.index('--cycle')+1]=='1':
                return self.complete(command,error='No such device',cleanup_unavailable_device_lost='removed',ram_unchanged=None)
            return self.complete(command)
        with patch.object(module,'device_present',side_effect=[False,True]),patch.object(module,'DEVICE_RETRY_DELAY',.001):
            self.assertEqual(self.run_fixture(child),('cycle_limit',0))
        names=[e['event'] for e in self.events()]
        self.assertIn('waiting_device',names);self.assertIn('device_candidate_returned',names)
        runs=[e['run_id'] for e in self.events() if e['event']=='cycle_started']
        self.assertEqual(len(set(runs)),2)
        self.assertEqual(self.record.summary['cycles_failed'],1)

    def test_missing_stream_waits_then_resolves_new_target(self):
        self.args.cycles=1
        with patch.object(module,'playback_nodes',return_value=[]), \
             patch.object(module,'build_command',side_effect=[ValueError('Expected exactly one Moonlight playback stream'),['offline-fixture']]), \
             patch.object(self.worker,'run_child',side_effect=self.complete), \
             patch.object(module,'STREAM_RETRY_DELAY',.001),contextlib.redirect_stdout(io.StringIO()):
            reason,code=self.worker.run()
        self.assertEqual((reason,code),('cycle_limit',0))
        self.assertIn('waiting_stream',[e['event'] for e in self.events()])
        self.assertIn('stream_available',[e['event'] for e in self.events()])

    def test_configuration_change_between_cycles_stops(self):
        self.config.check.side_effect=[None,ValueError('configuration changed')]
        self.assertEqual(self.run_fixture(),('configuration_changed',1))
        self.assertEqual(self.record.summary['cycles_started'],1)

    def test_missing_stream_timeout_and_metadata_failure_do_not_launch(self):
        self.args.max_wait=.002
        with patch.object(module,'playback_nodes',return_value=[]), \
             patch.object(module,'build_command',side_effect=ValueError('Expected exactly one Moonlight playback stream')), \
             patch.object(self.worker,'run_child') as child,patch.object(module,'STREAM_RETRY_DELAY',.001):
            self.assertEqual(self.worker.run(),('no_stream_timeout',0))
        child.assert_not_called()
        with patch.object(module,'playback_nodes',side_effect=OSError('metadata socket unavailable')), \
             patch.object(self.worker,'run_child') as child:
            self.assertEqual(self.worker.run(),('metadata_error',1))
        child.assert_not_called()

    def test_device_timeout_and_cycle_limit_do_not_resume_output(self):
        self.args.max_wait=.002
        with patch.object(module,'device_present',return_value=False),patch.object(module,'DEVICE_RETRY_DELAY',.001):
            self.assertEqual(self.worker.wait_device(),'no_device_timeout')
        self.args.cycles=1
        def lost(command):return self.complete(command,error='No such device',cleanup_unavailable_device_lost='removed')
        with patch.object(module,'device_present') as lookup:
            self.assertEqual(self.run_fixture(lost),('cycle_limit_after_failure',1))
        lookup.assert_not_called()

    def test_stop_during_child_completion_no_second_cycle(self):
        def stopped(command):
            self.worker.stop()
            return self.complete(command,stop_reason='signal')
        self.assertEqual(self.run_fixture(stopped),('signal',0))
        self.assertEqual(self.record.summary['cycles_started'],1)
        self.assertIn('stop_requested',[e['event'] for e in self.events()])

    def test_summary_reader_never_assumes_recording_pid_is_alive(self):
        report=recent_sessions(self.evidence)
        self.assertEqual(report['records'][0]['summary']['status'],'recording')
        self.assertFalse(report['records'][0]['liveness_verified'])
        self.record.finish('cycle_limit',0)
        self.assertEqual(recent_sessions(self.evidence)['records'][0]['summary']['status'],'stopped')
        other=self.evidence/identifier('supervisor');other.mkdir()
        (other/'summary.json').write_text('{')
        report=recent_sessions(self.evidence)
        self.assertEqual(len(report['records']),1)
        self.assertEqual(len(report['warnings']),1)

    def test_child_signal_does_not_restart_it(self):
        self.assertEqual(self.run_fixture(lambda cmd:self.complete(cmd,stop_reason='signal')),('signal',0))
        self.assertEqual(self.record.summary['cycles_started'],1)

    def test_stop_signal_forwarded_to_harmless_python_child(self):
        ready=self.root/'ready';observed=self.root/'signal'
        script='''import signal,time,sys
from pathlib import Path
def stop(sig,frame):
 Path(sys.argv[2]).write_text(str(sig))
 raise SystemExit(0)
signal.signal(signal.SIGTERM,stop)
Path(sys.argv[1]).write_text('ready')
time.sleep(5)
'''
        def stop_after_ready():
            deadline=time.monotonic()+3
            while not ready.exists() and time.monotonic()<deadline:time.sleep(.01)
            self.worker.stop()
        stopper=threading.Thread(target=stop_after_ready);stopper.start()
        try:
            self.assertEqual(self.worker.run_child([sys.executable,'-c',script,str(ready),str(observed)]),0)
            self.assertEqual(observed.read_text(),str(signal.SIGTERM))
            self.assertIsNone(self.worker.child)
        finally:stopper.join(timeout=4)

    def test_profile_and_resources_fingerprinted_and_changes_rejected(self):
        resources={}
        for key in ('preset','auto_gain','baseline'):
            p=self.root/(key+'.json');p.write_text('{}');resources[key]=str(p)
        self.profile.write_text(json.dumps(resources))
        configuration=Configuration(self.profile,lambda p:p,lambda path:Path(path))
        configuration.check()
        self.assertEqual(configuration.files[str(self.profile)],hashlib.sha256(self.profile.read_bytes()).hexdigest())
        Path(resources['baseline']).write_text('{"changed":true}')
        with self.assertRaises(ValueError):configuration.check()

    def test_invalid_tags_and_run_confirmation_rejected_before_metadata(self):
        for tags in (('../outside',self.record.path.name,1),(identifier('live-grip'),self.record.path.name,0),(None,self.record.path.name,1)):
            with self.assertRaises(ValueError):validate_tags(*tags)
        with patch.object(sys,'argv',['supervisor','--run']),patch.object(module,'playback_nodes') as nodes, \
             patch.object(module,'Configuration') as config,contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):module.main()
        nodes.assert_not_called();config.assert_not_called()

    def test_parent_lifecycle_eof_requests_stop_before_output(self):
        read_fd,write_fd=os.pipe()
        stopped=threading.Event()
        lifecycle=module.ParentLifecycle(read_fd,stopped.set)
        os.close(write_fd)
        try:
            lifecycle.start();self.assertTrue(stopped.is_set())
        finally:lifecycle.close()

    def test_parent_lifecycle_detects_service_disappearance(self):
        read_fd,write_fd=os.pipe()
        stopped=threading.Event();lifecycle=module.ParentLifecycle(read_fd,stopped.set)
        try:
            lifecycle.start();self.assertFalse(stopped.is_set())
            os.close(write_fd);write_fd=None
            self.assertTrue(stopped.wait(1))
        finally:
            if write_fd is not None:os.close(write_fd)
            lifecycle.close()

    def test_main_records_manifest_without_starting_audio(self):
        profile={'schema':1,'kind':'experimental-audio-only-grip-profile','sample_cap':SAMPLE_CAP,
                 'native_rumble_mix':False,'voice_suppression':False,'playback_application_name':'Moonlight',
                 'gain':.3,'default_seconds':10,'name':'offline main fixture'}
        for key in ('preset','auto_gain','baseline'):
            path=self.root/(key+'.json');path.write_text('{}');profile[key]=str(path)
        self.profile.write_text(json.dumps(profile))
        with patch.object(module,'ROOT',self.root),patch.object(sys,'argv',['supervisor','--profile',str(self.profile),'--cycles','1']), \
             patch.object(module.Supervisor,'run',return_value=('cycle_limit',0)), \
             patch.object(module,'playback_nodes',side_effect=AssertionError('no query')),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(module.main(),0)
        sessions=recent_sessions(self.evidence)
        self.assertTrue(any(r['summary']['status']=='stopped' for r in sessions['records']))
        # Duplicate hardware invocation rejected before any output actor runs.
        lease_path=self.root/'owner.lock'
        with output_lease(True,path=lease_path),patch.object(module,'ROOT',self.root), \
             patch.object(sys,'argv',['supervisor','--profile',str(self.profile),'--run','--rumble-off']), \
             patch.object(module,'output_lease',side_effect=lambda *a,**kw:output_lease(True,path=lease_path)), \
             patch.object(module.Supervisor,'run') as run,contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):module.main()
        run.assert_not_called()


class ResourcesAndRetention(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.evidence=self.root/'evidence';self.evidence.mkdir()
        self.profile=self.root/'profile.json';self.profile.write_text('{}')
        self.config=SimpleNamespace(path=self.profile,profile={},effective={},files={},check=Mock())
        self.args=SimpleNamespace(run=False,rumble_off=False,seconds=30,cycles=1,gap=0,max_wait=0,settle=0,keep_cycles=0)
        self.record=SessionRecord(self.evidence,identifier('supervisor'),self.config,{})
        self.worker=module.Supervisor(self.args,self.config,self.record,evidence_root=self.evidence)

    def tearDown(self):self.tmp.cleanup()

    def events(self):
        return [json.loads(l) for l in (self.record.path/'events.jsonl').read_text().splitlines()]

    def test_run_child_records_cpu_and_rss(self):
        script='import time;x=bytearray(24*1024*1024);time.sleep(0.35)'
        self.assertEqual(self.worker.run_child([sys.executable,'-c',script]),0)
        res=self.worker.last_resources
        self.assertIsNotNone(res)
        self.assertGreaterEqual(res['child_cpu_total_s'],0.0)
        self.assertGreater(res['max_tree_rss_kb'],4096)

    def test_cycle_finished_summarizes_resources(self):
        run_id=identifier('live-grip');self.record.cycle_started(1,run_id,['x'])
        result={'run_id':run_id,'supervisor_session_id':self.record.path.name,'supervisor_cycle':1,
                'cleanup_errors':[],'stop_reason':'duration_limit'}
        self.record.cycle_finished(1,run_id,0,result,'continue',
                                   resources={'child_cpu_total_s':1.5,'max_tree_rss_kb':2048})
        summary=json.loads((self.record.path/'summary.json').read_text())
        self.assertEqual(summary['child_cpu_s_sum'],1.5)
        self.assertEqual(summary['max_child_rss_kb'],2048)
        self.assertEqual(summary['last_child_cpu_s'],1.5)
        event=[e for e in self.events() if e['event']=='cycle_finished'][-1]
        self.assertEqual(event['resources']['max_tree_rss_kb'],2048)

    def test_events_rotate_when_capped(self):
        with patch('session_record.MAX_EVENTS_BYTES',200):
            for _ in range(30):
                self.record.event('noise',payload='y'*20)
        self.assertTrue((self.record.path/'events.jsonl.1').exists())
        self.assertLess((self.record.path/'events.jsonl').stat().st_size,200)

    def test_prune_cycles_strips_old_keeps_recent(self):
        def make():
            run_id=identifier('live-grip');path=self.evidence/run_id;path.mkdir()
            (path/'result.json').write_text(json.dumps({'run_id':run_id,'trace':[{'a':1}]*10}))
            (path/'renderer.log').write_text('x')
            return run_id,path
        r1,p1=make();r2,p2=make()
        self.record.cycle_started(1,r1,['x']);self.record.cycle_started(2,r2,['x'])
        self.assertEqual(self.record.prune_cycles(1),[r1])
        d1=json.loads((p1/'result.json').read_text())
        self.assertEqual(d1['trace'],[]);self.assertTrue(d1['trace_stripped'])
        self.assertFalse((p1/'renderer.log').exists())
        d2=json.loads((p2/'result.json').read_text())
        self.assertEqual(len(d2['trace']),10)
        self.assertEqual(self.record.prune_cycles(1),[])
        self.assertEqual(self.record.prune_cycles(0),[])


if __name__ == '__main__':unittest.main()
