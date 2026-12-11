# SPDX-License-Identifier: GPL-3.0-or-later
"""Virtual-clock observer timing; local sockets only, no clients or devices."""
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
sys.path.insert(0,str(Path(__file__).resolve().parent))
from socket_test_support import skip_if_sandbox_network_denied
from moonlight_feedback import observe
from moonlight_observe import saved_observation
from haptic_pcm_record import HEADER


class Timing(unittest.TestCase):
    def test_forward_only_pcm_starts_window_and_counts_missing_consumer(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=root/'observer.sock';target=root/'missing.sock'
            client=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
            clock=[0.0];sent=[False]
            stats={'received':0,'forwarded':0,'forward_dropped':0,'rejected':0,'last_valid_monotonic_ns':None}
            def select_mock(readers,*args):
                if not sent[0]:
                    sent[0]=True;clock[0]=.2
                    raw=HEADER.pack(b'XHPC',1,0,1,os.getpid(),0,1,time.monotonic_ns())+b'\x01\x00\x00\x00'
                    client.sendto(raw,str(path))
                    return [readers[0]],[],[]
                clock[0]+=.05
                return [],[],[]
            try:
                with patch('moonlight_feedback.time.monotonic',side_effect=lambda:clock[0]), \
                     patch('moonlight_feedback.select.select',side_effect=select_mock), \
                     contextlib.redirect_stdout(io.StringIO()):
                    report=observe(path,.2,0,wait_seconds=.3,forward_pcm_to=target,live_stats=stats)
                self.assertEqual(report['started_by'],'first_valid_forwarded_pcm')
                self.assertEqual(report['stop_reason'],'duration_limit')
                self.assertEqual(stats['received'],1)
                self.assertEqual(stats['forward_dropped'],1)
                self.assertEqual(stats['forwarded'],0)
                self.assertEqual(stats['phase'],'finished')
                self.assertEqual(stats['stop_reason'],'duration_limit')
                self.assertEqual(stats['remaining_seconds'],0)
                self.assertIsNotNone(stats['last_valid_monotonic_ns'])
            finally:
                client.close()

    def run_observer(self,actions,wait=.5,seconds=.1,manual=None,saved=False,record_seconds=0,auto_summarize=False):
        clock=[0.]
        actions=list(actions)
        with tempfile.TemporaryDirectory(prefix='observer-time-') as directory:
            root=Path(directory);path=root/'feedback.sock';evidence=root/'evidence'
            client=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
            read_fd,write_fd=os.pipe()
            if manual is not None:
                if manual:os.write(write_fd,manual)
                os.close(write_fd);write_fd=None
            def select_mock(readers,*args):
                if actions:
                    at,kind=actions.pop(0);clock[0]=at
                    if kind=='manual':return [read_fd],[],[]
                    if kind=='interrupt':raise KeyboardInterrupt
                    if kind in ('valid','invalid','raw','diagnostic'):
                        event=dict(schema=1,event='moonlight_feedback',kind='grip',player=0,low=1,high=0,
                            duration_ms=30,monotonic_ns=time.monotonic_ns(),sequence=1,pid=os.getpid(),physical_forwarded=False)
                        raw=json.dumps(event).encode() if kind=='valid' else b'invalid-json'
                        if kind=='diagnostic':
                            event.update(kind='pcm_diagnostic',low=0,high=0,duration_ms=0,
                                reason='unregistered_slot',reason_sample=1,sample_limit=4,owners=0,
                                slot_generation=2,received_pcm_sequence=10,previous_pcm_sequence=0)
                            raw=json.dumps(event).encode()
                        if kind=='raw':
                            raw=HEADER.pack(b'XHPC',1,0,1,os.getpid(),0,1,time.monotonic_ns())+b'\x00\x40\x00\xc0'
                        if kind=='rawzero':
                            raw=HEADER.pack(b'XHPC',1,0,1,os.getpid(),0,1,time.monotonic_ns())+b'\x00\x00\x00\x00'
                        client.sendto(raw,str(path))
                        return [readers[0]],[],[]
                clock[0]+=min(.01,args[-1])
                return [],[],[]
            output=io.StringIO()
            try:
                with patch('moonlight_feedback.time.monotonic',side_effect=lambda:clock[0]), \
                     patch('moonlight_feedback.select.select',side_effect=select_mock),contextlib.redirect_stdout(output):
                    try:
                        if saved:
                            result=saved_observation(path,seconds,0,evidence,wait_seconds=wait,
                                start_fd=read_fd if manual is not None else None,record_seconds=record_seconds,
                                auto_summarize=auto_summarize)
                            disk=json.loads((evidence/'summary.json').read_text())
                            log=[json.loads(line) for line in (evidence/'events.jsonl').read_text().splitlines()]
                            if auto_summarize:
                                verdict=json.loads((evidence/'verdict.json').read_text())
                                self.assertEqual(verdict['verdict'],result['verdict'])
                                disk['_verdict']=verdict['verdict']
                            if record_seconds:
                                self.assertEqual((evidence/'haptics.s16le').stat().st_size,result['pcm_recording']['bytes'])
                                self.assertEqual(json.loads((evidence/'haptics-index.json').read_text())['frames'],result['pcm_recording']['frames'])
                        else:
                            result=observe(path,seconds,0,wait_seconds=wait,
                                start_fd=read_fd if manual is not None else None)
                            disk=None;log=[]
                    except PermissionError as exc:
                        skip_if_sandbox_network_denied(self, exc, 'observer SO_PASSCRED/socket')
                        raise
                self.assertFalse(path.exists())
                return result,disk,log,output.getvalue()
            finally:
                client.close();os.close(read_fd)
                if write_fd is not None:os.close(write_fd)

    def test_late_first_feedback_gets_full_observation_window(self):
        result,_,_,_=self.run_observer([(.3,'valid')])
        self.assertTrue(result['observation_started'])
        self.assertEqual(result['started_by'],'first_valid_feedback')
        self.assertEqual(result['accepted'],1)
        self.assertAlmostEqual(result['waited_seconds'],.3)
        self.assertGreaterEqual(result['observed_seconds'],.1)
        self.assertEqual(result['stop_reason'],'duration_limit')

    def test_ready_file_is_written_only_after_observer_socket_bind(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=root/'feedback.sock';evidence=root/'evidence';ready=root/'ready'
            read_fd,write_fd=os.pipe();os.close(write_fd)
            output=io.StringIO()
            clock=[0.0]
            def tick():
                clock[0]+=0.2
                return clock[0]
            with patch('moonlight_feedback.select.select',return_value=([],[],[])) as poll, \
                 patch('moonlight_feedback.time.monotonic',side_effect=tick), \
                 contextlib.redirect_stdout(output):
                result=saved_observation(path,1,0,evidence,wait_seconds=1,start_fd=read_fd,ready_file=ready)
                self.assertEqual(result['stop_reason'],'waiting_timeout')
                self.assertFalse(path.exists())
                self.assertEqual(Path(ready.read_text()).name,'feedback.sock')
                poll.assert_called()
            os.close(read_fd)

    def test_waiting_timeout_is_not_a_zero_feedback_measurement(self):
        result,_,_,_=self.run_observer([(.1,'invalid')])
        self.assertFalse(result['observation_started'])
        self.assertEqual(result['stop_reason'],'waiting_timeout')
        self.assertEqual(result['waiting_rejected'],1)
        self.assertEqual(result['rejected'],0)
        self.assertEqual(result['observed_seconds'],0)

    def test_manual_enter_records_explicit_zero_feedback_window(self):
        result,_,_,_=self.run_observer([(.25,'manual')],manual=b'\n')
        self.assertTrue(result['observation_started'])
        self.assertEqual(result['started_by'],'manual_enter')
        self.assertEqual(result['accepted'],0)
        self.assertGreaterEqual(result['observed_seconds'],.1)

    def test_closed_stdin_does_not_start_timer(self):
        result,_,_,_=self.run_observer([(.1,'manual')],manual=b'')
        self.assertFalse(result['observation_started'])
        self.assertEqual(result['stop_reason'],'waiting_timeout')

    def test_interrupt_saves_result_and_socket_is_released(self):
        result,disk,log,_=self.run_observer([(.1,'manual'),(.15,'interrupt')],manual=b'\n',saved=True)
        self.assertEqual(result['stop_reason'],'interrupted')
        self.assertEqual(disk['status'],'finished')
        self.assertEqual(disk['started_by'],'manual_enter')
        self.assertEqual(log[0]['event'],'observer_ready')
        self.assertEqual(log[-1]['event'],'observer_summary')

    def test_no_events_waiting_timeout_is_saved(self):
        result,disk,_,_=self.run_observer([],saved=True)
        self.assertEqual(disk['stop_reason'],'waiting_timeout')
        self.assertFalse(disk['observation_started'])
        self.assertEqual(disk['accepted'],0)

    def test_immediate_mode_preserves_lowlevel_observer_contract(self):
        result,_,_,_=self.run_observer([(.01,'valid')],wait=0)
        self.assertEqual(result['started_by'],'immediate')
        self.assertEqual(result['accepted'],1)

    def test_raw_packets_rejected_when_not_explicitly_enabled(self):
        result,_,_,_=self.run_observer([(.1,'raw')])
        self.assertFalse(result['observation_started'])
        self.assertEqual(result['waiting_rejected'],1)

    def test_explicit_raw_record_reaches_file_without_logging_payload(self):
        result,disk,log,text=self.run_observer([(.1,'raw')],saved=True,record_seconds=1)
        self.assertEqual(result['started_by'],'first_nonzero_pcm_record')
        self.assertEqual(result['pcm_recording']['bytes'],4)
        self.assertEqual(disk['pcm_recording']['frames'],1)
        self.assertFalse(any('payload' in event or 'samples' in event for event in log))

    def test_zero_pcm_frame_does_not_start_recording(self):
        result,disk,_,_=self.run_observer([(.1,'rawzero')],saved=True,record_seconds=1)
        self.assertFalse(result['observation_started'])
        self.assertEqual(result['stop_reason'],'waiting_timeout')
        self.assertEqual(disk['pcm_recording']['frames'],0)

    def test_recording_ignores_legacy_and_zero_frames_until_nonzero_pcm(self):
        result,disk,_,_=self.run_observer([(.1,'valid'),(.2,'rawzero'),(.3,'raw')],
                                          seconds=1,saved=True,record_seconds=1)
        self.assertEqual(result['started_by'],'first_valid_feedback')  # observation pre-started by grip
        self.assertEqual(result['pcm_recording']['frames'],1)          # but recording only captured the nonzero frame
        self.assertEqual(disk['pcm_recording']['bytes'],4)

    def test_diagnostic_alone_never_starts_observation_but_is_saved(self):
        result,disk,log,_=self.run_observer([(.1,'diagnostic')],saved=True)
        self.assertFalse(result['observation_started'])
        self.assertEqual(result['stop_reason'],'waiting_timeout')
        self.assertEqual(result['pcm_diagnostic'],1)
        self.assertEqual(result['pcm_diagnostic_samples'],{'unregistered_slot':1})
        self.assertEqual(result['accepted'],0)
        self.assertTrue(any(e.get('reason')=='unregistered_slot' for e in log))
        self.assertEqual(disk['pcm_diagnostic'],1)

    def test_auto_summarize_writes_observed_empty_verdict(self):
        result,disk,_,_=self.run_observer([(.25,'manual')],manual=b'\n',saved=True,auto_summarize=True)
        self.assertEqual(result['verdict'],'observed_empty')
        self.assertEqual(disk['_verdict'],'observed_empty')

    def test_auto_summarize_writes_other_feedback_verdict(self):
        result,disk,_,_=self.run_observer([(.2,'valid')],saved=True,auto_summarize=True)
        self.assertEqual(result['verdict'],'other_feedback_only')
        self.assertEqual(disk['_verdict'],'other_feedback_only')


if __name__=='__main__':unittest.main()
