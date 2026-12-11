# SPDX-License-Identifier: GPL-3.0-or-later
"""Compile a header-only exporter fixture, never load SDL or open a controller."""
import hashlib
import errno
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent))
from socket_test_support import skip_if_sandbox_network_denied

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from moonlight_feedback import validate_event
import prepare_moonlight_feedback as prepare


class Feedback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory=tempfile.TemporaryDirectory(prefix='feedback-test-')
        cls.root=Path(cls.directory.name)
        cls.binary=cls.root/'exporter'
        source=cls.root/'fixture.cpp'
        source.write_text('#include "MoonlightFeedbackExport.h"\n'
            'int main(int argc,char**argv){return xhaptics_feedback::intercept('
            'static_cast<unsigned>(std::atoi(argv[1])),65535,1234,"grip")?42:0;}\n')
        subprocess.run(['c++','-std=c++17','-Wall','-Wextra','-Werror','-Wno-unused-parameter',
                        '-I'+str(ROOT/'src'),str(source),'-o',str(cls.binary)],check=True,capture_output=True)

    @classmethod
    def tearDownClass(cls):cls.directory.cleanup()

    def env(self,**values):
        env={key:value for key,value in os.environ.items() if not key.startswith('XHAPTICS_FEEDBACK_')}
        env.update(values)
        return env

    def run_exporter(self,player='0',**values):
        return subprocess.run([str(self.binary),player],env=self.env(**values),capture_output=True,timeout=3)

    def test_no_opt_in_preserves_original_exit(self):
        self.assertEqual(self.run_exporter().returncode,0)

    def test_selected_player_suppressed_even_if_receiver_absent(self):
        result=self.run_exporter(XHAPTICS_FEEDBACK_SOCKET=str(self.root/'missing.sock'),XHAPTICS_FEEDBACK_PLAYER='0')
        self.assertEqual(result.returncode,42)
        self.assertEqual(self.run_exporter('1',XHAPTICS_FEEDBACK_SOCKET=str(self.root/'missing.sock'),
                          XHAPTICS_FEEDBACK_PLAYER='0').returncode,0)

    def test_observe_only_suppresses_other_players_without_changing_default(self):
        self.assertEqual(self.run_exporter('1',XHAPTICS_FEEDBACK_SOCKET=str(self.root/'missing.sock'),
            XHAPTICS_FEEDBACK_PLAYER='0',XHAPTICS_FEEDBACK_OBSERVE_ONLY='1').returncode,42)
        self.assertEqual(self.run_exporter('1',XHAPTICS_FEEDBACK_SOCKET=str(self.root/'missing.sock'),
            XHAPTICS_FEEDBACK_PLAYER='0',XHAPTICS_FEEDBACK_OBSERVE_ONLY='0').returncode,0)
        self.assertEqual(self.run_exporter('1',XHAPTICS_FEEDBACK_OBSERVE_ONLY='1').returncode,0)

    def test_invalid_player_fails_closed_and_never_forwards(self):
        for value in ('','bad','-1','16'):
            result=self.run_exporter(XHAPTICS_FEEDBACK_SOCKET='/missing',XHAPTICS_FEEDBACK_PLAYER=value)
            self.assertEqual(result.returncode,42)

    def test_private_datagram_roundtrip_with_kernel_credentials(self):
        with tempfile.TemporaryDirectory(prefix='mlfeedback-') as directory:
            path=Path(directory)/'feedback.sock'
            server=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
            try:
                try:
                    server.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
                except PermissionError as exc:
                    skip_if_sandbox_network_denied(self, exc, 'SO_PASSCRED')
                    raise
                server.bind(str(path));os.chmod(path,0o600);server.settimeout(2)
                result=self.run_exporter(XHAPTICS_FEEDBACK_SOCKET=str(path),XHAPTICS_FEEDBACK_PLAYER='0')
                self.assertEqual(result.returncode,42)
                raw,ancillary,_,_=server.recvmsg(4096,socket.CMSG_SPACE(12))
                credentials=next(v for level,kind,v in ancillary
                    if level==socket.SOL_SOCKET and kind==socket.SCM_CREDENTIALS)
                pid,uid,_=struct.unpack('3i',credentials[:12])
                event=validate_event(raw,uid,pid,0,time.monotonic_ns(),{})
                self.assertEqual((event['low'],event['high']),(65535,1234))
                self.assertIs(event['physical_forwarded'],False)
            finally:server.close()

    def event(self):
        return dict(schema=1,event='moonlight_feedback',kind='grip',player=0,low=50,high=10,
                    duration_ms=30000,monotonic_ns=1000000000,sequence=1,pid=os.getpid(),physical_forwarded=False)

    def test_stale_foreign_and_malformed_feedback_refused(self):
        event=self.event()
        mutations=({'player':1},{'pid':1},{'low':65536},{'low':True},{'physical_forwarded':True},
                   {'kind':'input'},{'monotonic_ns':1},{'monotonic_ns':2000000000})
        for values in mutations:
            with self.subTest(values=values),self.assertRaises(ValueError):
                validate_event(json.dumps(dict(event,**values)).encode(),os.getuid(),os.getpid(),0,1100000000,{})
        with self.assertRaises(ValueError):validate_event(json.dumps(event),os.getuid()+1,os.getpid(),0,1100000000,{})
        sequences={}
        validate_event(json.dumps(event),os.getuid(),os.getpid(),0,1100000000,sequences)
        with self.assertRaises(ValueError):validate_event(json.dumps(event),os.getuid(),os.getpid(),0,1100000000,sequences)

    def test_blocked_pcm_speaker_and_steam_are_metadata_not_waveforms(self):
        for kind in ('pcm_blocked','speaker_blocked','steam_blocked','settings_blocked'):
            event=dict(self.event(),kind=kind,low=0,high=0)
            result=validate_event(json.dumps(event),os.getuid(),os.getpid(),0,1100000000,{})
            self.assertEqual(result['kind'],kind)
            self.assertEqual((result['low'],result['high']),(0,0))

    def test_source_patcher_changes_only_feedback_exits_and_rejects_unknown_source(self):
        source=('void untouched_input() {}\n'
          'void SdlInputHandler::rumble(unsigned short controllerNumber, unsigned short lowFreqMotor, unsigned short highFreqMotor)\n{\nSDL_GameControllerRumble(0,0,0,0);\n}\n'
          'void SdlInputHandler::rumbleTriggers(uint16_t controllerNumber, uint16_t leftTrigger, uint16_t rightTrigger)\n{\nSDL_GameControllerRumbleTriggers(0,0,0,0);\n}\n'
          'void SdlInputHandler::setAdaptiveTriggers(uint16_t controllerNumber, DualSenseOutputReport *report){\nSDL_GameControllerSendEffect(0,report,0);\nSDL_free(report);\n}\n').encode()
        before,after=prepare.patch_source(source)
        self.assertIn('void untouched_input() {}',after)
        self.assertEqual(after.count('xhaptics_feedback::intercept('),3)
        self.assertIn('SDL_free(report);',after)
        self.assertEqual(before.encode(),source)
        with self.assertRaises(ValueError):prepare.patch_source(b'unknown version')
        with self.assertRaisesRegex(ValueError,'already contains'):prepare.patch_source(after.encode())
        # Upstream VRR/input/rendering changes outside feedback are retained,
        # rather than rejected merely because the whole-file hash changed.
        drift=b'void new_vrr_frame_pacing() { const char* s="{not a brace}"; }\n'+source
        _,patched=prepare.patch_source(drift)
        self.assertIn('void new_vrr_frame_pacing()',patched)
        self.assertTrue(patched.endswith(after.split('\n',1)[1]))
        for mutation in (source.replace(b'unsigned short lowFreqMotor',b'uint32_t lowFreqMotor'),
                         source.replace(b'SDL_free(report);',b'custom_delete(report);'),
                         source.replace(b'SDL_GameControllerRumble(',b'new_feedback_path('),
                         source+source):
            with self.assertRaises(ValueError):prepare.patch_source(mutation)

    def test_complete_patch_applies_cleanly_without_altering_upstream_tree(self):
        source=('void SdlInputHandler::rumble(unsigned short controllerNumber, unsigned short lowFreqMotor, unsigned short highFreqMotor)\n{SDL_GameControllerRumble(0,0,0,0);}\n'
          'void SdlInputHandler::rumbleTriggers(uint16_t controllerNumber, uint16_t leftTrigger, uint16_t rightTrigger)\n{SDL_GameControllerRumbleTriggers(0,0,0,0);}\n'
          'void SdlInputHandler::setAdaptiveTriggers(uint16_t controllerNumber, DualSenseOutputReport *report)\n{SDL_GameControllerSendEffect(0,report,0);SDL_free(report);}\n').encode()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); tree=root/'upstream'; target=tree/prepare.SOURCE_PATH
            target.parent.mkdir(parents=True);target.write_bytes(source)
            output=root/'generated'
            command=[sys.executable,str(ROOT/'tools/prepare_moonlight_feedback.py'),
                     '--source',str(target),'--out',str(output)]
            subprocess.run(command+['--check'],check=True,capture_output=True)
            self.assertFalse(output.exists())
            subprocess.run(command,check=True,capture_output=True)
            manifest=json.loads((output/'manifest.json').read_text())
            self.assertEqual(manifest['patch_format'],2)
            self.assertEqual(manifest['source_sha256'],hashlib.sha256(source).hexdigest())
            subprocess.run(['git','apply','--check',str(output/'feedback.patch')],cwd=tree,check=True,capture_output=True)
            self.assertEqual(target.read_bytes(),source)
            self.assertFalse((target.parent/prepare.HEADER_NAME).exists())
            previous=['--previous-manifest',str(output/'manifest.json'),'--check']
            target.write_bytes(b'// unrelated VRR sync\n'+source)
            subprocess.run(command+previous,check=True,capture_output=True)
            target.write_bytes(source.replace(b'SDL_GameControllerRumble(0,0,0,0);',
                                             b'new_route();SDL_GameControllerRumble(0,0,0,0);'))
            refused=subprocess.run(command+previous,capture_output=True,text=True)
            self.assertNotEqual(refused.returncode,0)
            self.assertIn('feedback bodies changed',refused.stderr)
            subprocess.run(command+previous+['--accept-feedback-changes'],check=True,capture_output=True)

    def test_vrr_extra_haptics_are_reported_not_claimed_suppressed(self):
        source=('void a(){ DualSenseHaptics::playing(0); SteamControllerHost::rumble(0); }\n'
          'void SdlInputHandler::rumble(unsigned short controllerNumber, unsigned short lowFreqMotor, unsigned short highFreqMotor)\n{SDL_GameControllerRumble(0,0,0,0);}\n'
          'void SdlInputHandler::rumbleTriggers(uint16_t controllerNumber, uint16_t leftTrigger, uint16_t rightTrigger)\n{SDL_GameControllerRumbleTriggers(0,0,0,0);}\n'
          'void SdlInputHandler::setAdaptiveTriggers(uint16_t controllerNumber, DualSenseOutputReport *report)\n{SDL_GameControllerSendEffect(0,report,0);SDL_free(report);}\n').encode()
        report=prepare.source_report(source,{})
        self.assertEqual(report['additional_haptics_detected'],['DualSenseHaptics','SteamControllerHost'])
        self.assertIn('not all VRR',report['scope'])
        self.assertEqual(set(report['feedback_body_sha256']),{'rumble','rumbleTriggers','setAdaptiveTriggers'})

    def test_observer_cli_records_fixture_export_and_removes_only_own_socket(self):
        with tempfile.TemporaryDirectory(prefix='mlobserver-') as directory:
            path=Path(directory)/'feedback.sock'
            observer=subprocess.Popen([sys.executable,str(ROOT/'tools/moonlight_feedback.py'),
                '--listen','--socket',str(path),'--player','0','--seconds','1'],
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                env=dict(os.environ,XDG_RUNTIME_DIR=directory))
            try:
                import select
                ready=[]
                deadline=time.monotonic()+3
                while time.monotonic()<deadline and not ready:
                    if observer.poll() is not None:
                        error=observer.stderr.read()
                        if 'Operation not permitted' in error or 'PermissionError' in error:
                            self.skipTest('sandbox denied local observer socket (EPERM)')
                        self.fail('observer exited before ready: '+error)
                    try:
                        ready=select.select([observer.stdout],[],[],.05)[0]
                    except PermissionError as exc:
                        skip_if_sandbox_network_denied(self, exc, 'local observer socket')
                    except OSError as exc:
                        if getattr(exc, 'errno', None) == 1:
                            self.skipTest('sandbox denied local observer socket (EPERM)')
                        raise
                if not ready:
                    if observer.poll() is not None:
                        error=observer.stderr.read()
                        if 'Operation not permitted' in error or 'PermissionError' in error:
                            self.skipTest('sandbox denied local observer socket (EPERM)')
                        self.fail('observer exited before ready: '+error)
                    self.fail('observer did not announce readiness')
                self.assertTrue(ready)
                line=observer.stdout.readline()
                if not line:
                    error=observer.stderr.read()
                    if 'Operation not permitted' in error or 'PermissionError' in error:
                        self.skipTest('sandbox denied local observer socket (EPERM)')
                    self.fail('observer wrote no ready event: '+error)
                ready=json.loads(line)
                self.assertEqual(ready['event'],'observer_ready')
                self.assertEqual(self.run_exporter(XHAPTICS_FEEDBACK_SOCKET=str(path),
                    XHAPTICS_FEEDBACK_PLAYER='0').returncode,42)
                remaining,errors=observer.communicate(timeout=4)
                self.assertEqual(observer.returncode,0,errors)
                lines=[json.loads(line) for line in remaining.splitlines()]
                self.assertEqual(lines[-1]['accepted'],1)
                self.assertEqual(lines[-1]['nonzero'],1)
                self.assertFalse(path.exists())
            finally:
                if observer.poll() is None:observer.terminate();observer.wait(timeout=3)
                observer.stdout.close();observer.stderr.close()


if __name__=='__main__':unittest.main()
