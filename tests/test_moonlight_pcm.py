# SPDX-License-Identifier: GPL-3.0-or-later
"""C++ synthetic PCM statistics and lifetime; no SDL/input/HID/real stream."""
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

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from socket_test_support import skip_if_sandbox_network_denied
sys.path.insert(0,str(ROOT/'tools'))
from moonlight_feedback import validate_event


class PcmObservation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(prefix='pcm-fixture-')
        cls.directory=Path(cls.tmp.name)
        cls.binary=cls.directory/'fixture'
        source=cls.directory/'fixture.cpp'
        source.write_text(r'''#include "MoonlightFeedbackExport.h"
#include <iostream>
#include <thread>
int main(int argc,char** argv) {
    using namespace xhaptics_feedback;
    const char* scenario=argv[1];
    resetPcmObservation();
    const uint8_t raw[]={0x00,0x80,0xff,0x7f,0x00,0x00,0x00,0xc0};
    if (!std::strcmp(scenario,"backfill")) {
        if(!observePcm(0,100,raw,2))return 22;                 // backfill registers observer
        if(!registerPcmSlot(0,10))return 23;                   // real id replaces placeholder
        if(pcmRegistry().slots[0].owners!=1)return 24;
        if(!observePcm(0,101,raw,2))return 25;
        unregisterPcmSlot(0,10);
        if(pcmRegistry().slots[0].owners!=0)return 26;
        return 0;
    }
    if (!std::strcmp(scenario,"diagnostics")) {
        for(unsigned n=0;n<20;++n)observePcm(0,n,raw,2);
        if(!registerPcmSlot(0,10))return 20;
        if(!observePcm(0,100,raw,2))return 21;
        observePcm(0,100,raw,2);observePcm(0,99,raw,2);
        observePcm(0,101,nullptr,2);
        std::atomic<bool> ready{false},release{false};
        std::thread busy([&](){std::lock_guard<std::mutex> lock(pcmRegistry().mutex);
            ready=true;while(!release.load())std::this_thread::yield();});
        while(!ready.load())std::this_thread::yield();
        observePcm(0,101,raw,2);release=true;busy.join();
        registerPcmSlot(0,11);observePcm(0,101,raw,2);
        unregisterPcmSlot(0,10);unregisterPcmSlot(0,11);
        return 0;
    }
    bool registered=registerPcmSlot(0,10);
    if (!std::strcmp(scenario,"disabled")) {std::cout<<registered;return 0;}
    if (!registered || registerPcmSlot(1,20)) return 2;
    if (!std::strcmp(scenario,"lifetime")) {
        if (!observePcm(0,100,raw,2)) return 3;
        if (observePcm(0,100,raw,2)||observePcm(0,99,raw,2)) return 4;
        if (observePcm(1,101,raw,2)||observePcm(0,101,nullptr,2)||observePcm(0,101,raw,0)||observePcm(0,101,raw,241)) return 5;
        unregisterPcmSlot(0,10);
        if(observePcm(0,101,raw,2))return 6;
        if(!registerPcmSlot(0,11)||!observePcm(0,0,raw,2))return 7;
        resetPcmObservation();
        if(!observePcm(0,1,raw,2))return 8;   // backfill re-registers and accepts after session reset
        return 0;
    }
    if (!std::strcmp(scenario,"ambiguous")) {
        if(registerPcmSlot(0,11)||observePcm(0,1,raw,2))return 9;
        unregisterPcmSlot(0,10);
        if(observePcm(0,2,raw,2))return 10;
        unregisterPcmSlot(0,11);
        if(!registerPcmSlot(0,12)||!observePcm(0,1,raw,2))return 11;
        return 0;
    }
    if (!std::strcmp(scenario,"duplicate_instance")) {
        if(!registerPcmSlot(0,10)||!observePcm(0,100,raw,2))return 15;
        unregisterPcmSlot(0,99);
        if(!observePcm(0,101,raw,2)||pcmRegistry().slots[0].owners!=1)return 16;
        unregisterPcmSlot(0,10);
        if(observePcm(0,102,raw,2))return 17;
        return 0;
    }
    if (!std::strcmp(scenario,"different_instances")) {
        if(registerPcmSlot(0,11)||observePcm(0,101,raw,2))return 18;
        unregisterPcmSlot(0,10);
        if(observePcm(0,102,raw,2))return 19;
        unregisterPcmSlot(0,11);
        return 0;
    }
    if (!std::strcmp(scenario,"wrap")) {
        if(!observePcm(0,0xffffffffU,raw,2)||!observePcm(0,0,raw,2)||observePcm(0,0xffffffffU,raw,2))return 12;
        return 0;
    }
    if (!std::strcmp(scenario,"silence")) {
        const uint8_t zero[8]={};return observePcm(0,1,zero,2)?0:13;
    }
    return observePcm(0,1,raw,2)?0:14;
}''')
        subprocess.run(['c++','-std=c++17','-pthread','-Wall','-Wextra','-Werror','-Wno-unused-parameter',
                        '-I'+str(ROOT/'src'),str(source),'-o',str(cls.binary)],capture_output=True,check=True)

    @classmethod
    def tearDownClass(cls):cls.tmp.cleanup()

    def receive(self,scenario='samples',pcm=True,observe=True,diagnostics=False):
        with tempfile.TemporaryDirectory(prefix='pcmsock-') as directory:
            path=Path(directory)/'socket'
            server=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
            try:
                try:
                    server.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
                except PermissionError as exc:
                    skip_if_sandbox_network_denied(self, exc, 'SO_PASSCRED')
                    raise
                server.bind(str(path));path.chmod(0o600);server.settimeout(.1)
                env={k:v for k,v in os.environ.items() if not k.startswith('XHAPTICS_FEEDBACK_')}
                env.update(XHAPTICS_FEEDBACK_SOCKET=str(path),XHAPTICS_FEEDBACK_PLAYER='0',
                            XHAPTICS_FEEDBACK_OBSERVE_ONLY='1' if observe else '0',
                            XHAPTICS_FEEDBACK_PCM_OBSERVE='1' if pcm else '0')
                if diagnostics:env['XHAPTICS_FEEDBACK_PCM_DIAGNOSTICS']='1'
                result=subprocess.run([str(self.binary),scenario],capture_output=True,text=True,env=env,timeout=3)
                self.assertEqual(result.returncode,0,result.stderr)
                records=[];sequences={}
                while True:
                    try:raw,ancillary,_,_=server.recvmsg(4096,socket.CMSG_SPACE(12))
                    except socket.timeout:break
                    credentials=next(value for level,kind,value in ancillary if level==socket.SOL_SOCKET and kind==socket.SCM_CREDENTIALS)
                    pid,uid,_=struct.unpack('3i',credentials[:12])
                    records.append(validate_event(raw,uid,pid,0,time.monotonic_ns(),sequences))
                return result,records
            finally:server.close()

    def test_pcm_opt_in_needs_both_observation_flags(self):
        for pcm,observe in ((False,True),(True,False),(False,False)):
            result,events=self.receive('disabled',pcm,observe)
            self.assertEqual(result.stdout,'0');self.assertEqual(events,[])

    def test_little_endian_signed_peak_rms_and_no_samples(self):
        _,events=self.receive()
        self.assertEqual(len(events),1)
        data=events[0]
        self.assertEqual(data['kind'],'pcm_observed')
        self.assertEqual((data['peak_left'],data['peak_right']),(32768,32767))
        self.assertEqual(data['nonzero_samples'],3)
        self.assertEqual((data['rms_left'],data['rms_right']),(23170,25904))
        self.assertEqual(data['duration_ms'],0)
        self.assertFalse(any(key in data for key in ('pcm','samples','payload')))

    def test_lifecycle_rejects_stale_duplicate_unregistered_and_resets_generation(self):
        _,events=self.receive('lifetime')
        observed=[e for e in events if e['kind']=='pcm_observed']
        self.assertEqual([e['pcm_sequence'] for e in observed],[100,0,1])
        generations=[e['slot_generation'] for e in observed]
        self.assertLess(generations[0],generations[1])
        self.assertLess(generations[1],generations[2])

    def test_ambiguous_slot_fails_until_all_owners_leave(self):
        _,events=self.receive('ambiguous');self.assertEqual(len(events),1)

    def test_same_instance_reannouncement_is_idempotent_and_unknown_removal_ignored(self):
        _,events=self.receive('duplicate_instance')
        observed=[e['pcm_sequence'] for e in events if e['kind']=='pcm_observed']
        self.assertEqual(observed,[100,101])

    def test_different_instances_share_player_fail_closed_until_all_leave(self):
        _,events=self.receive('different_instances')
        self.assertEqual(len([e for e in events if e['kind']=='pcm_observed']),0)

    def test_sequence_wrap_is_allowed_old_wrap_is_not(self):
        _,events=self.receive('wrap');self.assertEqual([e['pcm_sequence'] for e in events],[2**32-1,0])

    def test_zero_pcm_is_not_nonzero_haptics(self):
        _,events=self.receive('silence');self.assertEqual(events[0]['nonzero_samples'],0)
        self.assertEqual(events[0]['peak_left'],0);self.assertEqual(events[0]['rms_right'],0)

    def test_statistics_validator_rejects_inconsistent_or_raw_sample_event(self):
        _,events=self.receive();event=events[0]
        for changes in ({'pcm_frames':241},{'peak_left':32769},{'rms_left':32769},
                        {'nonzero_samples':5},{'samples':[1,2]},{'pcm_rate':1000},{'slot_generation':0}):
            with self.assertRaises(ValueError):
                validate_event(json.dumps(dict(event,**changes)),os.getuid(),event['pid'],0,event['monotonic_ns'],{})

    def test_diagnostics_identify_rejections_without_relaxing_them_and_are_bounded(self):
        _,events=self.receive('diagnostics',diagnostics=True)
        diagnostics=[e for e in events if e['kind']=='pcm_diagnostic']
        reasons={e['reason'] for e in diagnostics}
        self.assertTrue({'session_reset','slot_registered','duplicate_sequence',
            'out_of_order_sequence','invalid_payload','registry_busy','ambiguous_slot','slot_removed'}<=reasons)
        # The first pre-register PCM callback self-heals (backfill), so no
        # unregistered_slot reason is produced anymore.
        self.assertNotIn('unregistered_slot',reasons)
        self.assertEqual(len([e for e in events if e['kind']=='pcm_observed']),21)
        self.assertFalse(any('samples' in e or 'pcm' in e or 'payload' in e for e in diagnostics))

    def test_backfill_self_heals_late_registration(self):
        _, events = self.receive('backfill', diagnostics=True)
        self.assertEqual([e['pcm_sequence'] for e in events if e['kind'] == 'pcm_observed'], [100, 101])
        registered = [e for e in events if e.get('reason') == 'slot_registered']
        self.assertTrue(registered)

    def test_diagnostics_are_off_by_default_even_when_rejections_occur(self):
        _,events=self.receive('diagnostics')
        self.assertEqual(len(events),21)
        self.assertTrue(all(e['kind']=='pcm_observed' for e in events))


if __name__=='__main__':unittest.main()
