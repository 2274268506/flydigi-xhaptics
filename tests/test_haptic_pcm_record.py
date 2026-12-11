# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic haptic samples only; no stream, game audio, input or controller."""
import hashlib
import errno
import json
import math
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
sys.path.insert(0,str(ROOT/'tools'))
from haptic_pcm_record import PcmRecorder, decode_packet, HEADER, MAX_PACKETS, MAX_SECONDS
from convert_haptic_pcm import load_recording, load_recording_source, resample, source_stats, make_sample, filter_pairs, filter_stream
from offline_grip_mix import mix_grips, MAX_SECONDS as MIX_MAX_SECONDS
from moonlight_observe import client_command, checked_client, direct_client_command


def packet(sequence=0, generation=1, frames=240, stamp=1000000000, payload=None):
    if payload is None:payload=struct.pack('<hh',32767,-16384)*frames
    return HEADER.pack(b'XHPC',1,0,frames,os.getpid(),sequence,generation,stamp)+payload


class Records(unittest.TestCase):
    def test_default_command_does_not_enable_raw_export_and_opt_in_is_bounded(self):
        normal=client_command(Path('/client'),Path('/socket'),0,pcm=True)
        self.assertFalse(any('RECORD_SECONDS' in x for x in normal))
        enabled=client_command(Path('/client'),Path('/socket'),0,pcm=True,record_seconds=5)
        self.assertIn('XHAPTICS_FEEDBACK_PCM_RECORD_SECONDS=5',enabled)
        for duration in (-1,61,True):
            with self.assertRaises(ValueError):client_command(Path('/client'),Path('/socket'),0,pcm=True,record_seconds=duration)
        with self.assertRaises(ValueError):client_command(Path('/client'),Path('/socket'),0,record_seconds=1)

    def test_direct_command_is_minimal_and_keeps_observe_only(self):
        cmd=direct_client_command(Path('/client'),Path('/consumer/forward.sock'),0)
        env=[x for x in cmd if x.startswith('XHAPTICS_FEEDBACK_')]
        self.assertEqual(env,['XHAPTICS_FEEDBACK_SOCKET=/consumer/forward.sock','XHAPTICS_FEEDBACK_PLAYER=0',
                              'XHAPTICS_FEEDBACK_OBSERVE_ONLY=1','XHAPTICS_FEEDBACK_PCM_OBSERVE=1'])
        for absent in ('RECORD_SECONDS','PCM_CONTINUOUS','PCM_DIAGNOSTICS'):
            self.assertFalse(any(absent in x for x in cmd), absent)
        for bad in (16,-1,True):
            with self.assertRaises(ValueError):direct_client_command(Path('/client'),Path('/s.sock'),bad)

    def test_recording_requires_build_attestation(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);binary=root/'client';binary.write_bytes(b'x');manifest=root/'build.json'
            record=dict(observation_guards=True,pcm_observation_capability=True,binary_sha256=hashlib.sha256(b'x').hexdigest())
            manifest.write_text(json.dumps(record))
            with self.assertRaises(ValueError):checked_client(binary,manifest,pcm=True,recording=True)
            record['pcm_recording_capability']=True;manifest.write_text(json.dumps(record))
            self.assertEqual(checked_client(binary,manifest,pcm=True,recording=True),binary)

    def test_record_roundtrip_is_bit_exact_and_keeps_index(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder=PcmRecorder(directory,1)
            recorder.add(packet(),os.getuid(),os.getpid(),0,1000000000)
            recorder.add(packet(1,stamp=1005000000),os.getuid(),os.getpid(),0,1005000000)
            recorder.close()
            samples,index=load_recording(directory)
            self.assertEqual(len(samples),480)
            self.assertEqual(samples[0],(32767,-16384))
            self.assertEqual(index['bytes'],1920)
            self.assertEqual(index['packet_index'][1]['offset_frames'],240)
            self.assertEqual(index['sha256'],hashlib.sha256((Path(directory)/'haptics.s16le').read_bytes()).hexdigest())

    def test_bad_identity_sizes_staleness_and_replay_refused(self):
        raw=packet()
        for data,uid,pid,slot,now in ((raw,os.getuid()+1,os.getpid(),0,1000000000),
              (raw,os.getuid(),1,0,1000000000),(raw,os.getuid(),os.getpid(),1,1000000000),
              (raw[:-1],os.getuid(),os.getpid(),0,1000000000),
              (raw,os.getuid(),os.getpid(),0,1300000000),(raw,os.getuid(),os.getpid(),0,900000000)):
            with self.assertRaises(ValueError):decode_packet(data,uid,pid,slot,now)
        with tempfile.TemporaryDirectory() as directory:
            recorder=PcmRecorder(directory,1)
            try:
                recorder.add(raw,os.getuid(),os.getpid(),0,1000000000)
                with self.assertRaises(ValueError):recorder.add(raw,os.getuid(),os.getpid(),0,1000000000)
                with self.assertRaises(ValueError):recorder.add(packet(1,generation=2),os.getuid(),os.getpid(),0,1000000000)
            finally:recorder.close()

    def test_gap_is_recorded_but_conversion_refuses_not_concatenates(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder=PcmRecorder(directory,1)
            recorder.add(packet(0),os.getuid(),os.getpid(),0,1000000000)
            recorder.add(packet(2,stamp=1010000000),os.getuid(),os.getpid(),0,1010000000)
            recorder.close()
            self.assertEqual(recorder.stats()['gaps'][0]['missing_sequences'],1)
            with self.assertRaisesRegex(ValueError,'discontinuous'):load_recording(directory)

    def test_source_duration_and_byte_budget_are_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder=PcmRecorder(directory,1)
            try:
                for i in range(200):self.assertTrue(recorder.add(packet(i,stamp=1000000000+i*5000000),os.getuid(),os.getpid(),0,1000000000+i*5000000))
                self.assertFalse(recorder.add(packet(200,stamp=2000000000),os.getuid(),os.getpid(),0,2000000000))
                self.assertEqual(recorder.stats()['bytes'],192000)
                self.assertEqual(recorder.stats()['frames'],48000)
            finally:recorder.close()
        with tempfile.TemporaryDirectory() as directory:
            recorder=PcmRecorder(directory,1)
            try:
                recorder.add(packet(),os.getuid(),os.getpid(),0,1000000000)
                self.assertFalse(recorder.add(packet(1,stamp=2000000001),os.getuid(),os.getpid(),0,2000000001))
            finally:recorder.close()

    def test_existing_record_file_is_never_overwritten_and_hash_change_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder=PcmRecorder(directory,1)
            recorder.add(packet(),os.getuid(),os.getpid(),0,1000000000);recorder.close()
            with self.assertRaises(FileExistsError):PcmRecorder(directory,1)
            path=Path(directory)/'haptics.s16le';path.write_bytes(bytes(path.stat().st_size))
            with self.assertRaises(ValueError):load_recording(directory)

    def test_raw_capture_directory_private_and_symlinks_refused(self):
        with tempfile.TemporaryDirectory(prefix='pcm-permissions-') as parent:
            directory=Path(parent)/'private'
            recorder=PcmRecorder(directory,1)
            self.assertEqual(directory.stat().st_mode&0o777,0o700)
            self.assertEqual((directory/'haptics.s16le').stat().st_mode&0o777,0o600)
            recorder.close()
            public=Path(parent)/'public';public.mkdir(mode=0o755)
            public.chmod(0o755)
            with self.assertRaises(ValueError):PcmRecorder(public,1)
            target=Path(parent)/'target';target.mkdir(mode=0o700)
            link=Path(parent)/'link';link.symlink_to(target,target_is_directory=True)
            with self.assertRaises(ValueError):PcmRecorder(link,1)

    def test_resampler_preserves_sides_silence_and_suppresses_alias(self):
        silence,metrics=resample([(0,0)]*4800)
        self.assertEqual(silence,[(0.,0.)]*100)
        self.assertEqual(metrics['clipped_channel_samples'],0)
        samples=[(round(20000*math.sin(2*math.pi*80*i/48000)),0) for i in range(4800)]
        output,_=resample(samples)
        self.assertTrue(all(right==0 for _,right in output))
        self.assertLessEqual(max(abs(left) for left,_ in output),.06)
        high=[(round(20000*math.sin(2*math.pi*4000*i/48000)),0) for i in range(4800)]
        rejected,_=resample(high)
        low_rms=math.sqrt(sum(l*l for l,_ in output[10:-10])/80)
        high_rms=math.sqrt(sum(l*l for l,_ in rejected[10:-10])/80)
        self.assertLess(high_rms,low_rms*.01)
        # gain is a pre-clamp scale factor: 0.07 is allowed but output stays <=cap.
        out07,_=resample(samples,.07)
        self.assertLessEqual(max(abs(v) for pair in out07 for v in pair),.06)
        for bad in (0,1.5,True):
            with self.assertRaises(ValueError):resample(samples,bad)


class ExportFixture(unittest.TestCase):
    def test_cpp_record_export_is_explicit_and_exact_bytes(self):
        with tempfile.TemporaryDirectory(prefix='pcmraw-') as directory:
            root=Path(directory);source=root/'fixture.cpp';binary=root/'fixture'
            source.write_text('#include "MoonlightFeedbackExport.h"\nint main(){using namespace xhaptics_feedback;resetPcmObservation();'
                'if(!registerPcmSlot(0,10))return 2;const uint8_t p[]={0,128,255,127};return observePcm(0,1,p,1)?0:3;}')
            subprocess.run(['c++','-std=c++17','-pthread','-I'+str(ROOT/'src'),str(source),'-o',str(binary)],check=True,capture_output=True)
            for recording in (False,True):
                path=root/'feedback.sock';server=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
                try:
                    try:
                        server.bind(str(path))
                    except PermissionError as exc:
                        if exc.errno == errno.EPERM:
                            self.skipTest('sandbox denies Unix datagram socket bind (EPERM)')
                        raise
                    path.chmod(0o600);server.settimeout(.05)
                    env={k:v for k,v in os.environ.items() if not k.startswith('XHAPTICS_FEEDBACK_')}
                    env.update(XHAPTICS_FEEDBACK_SOCKET=str(path),XHAPTICS_FEEDBACK_PLAYER='0',
                        XHAPTICS_FEEDBACK_OBSERVE_ONLY='1',XHAPTICS_FEEDBACK_PCM_OBSERVE='1')
                    if recording:env['XHAPTICS_FEEDBACK_PCM_RECORD_SECONDS']='1'
                    subprocess.run([str(binary)],env=env,check=True,capture_output=True,timeout=3)
                    raw=[];stats=[]
                    while True:
                        try:data=server.recv(4096)
                        except socket.timeout:break
                        (raw if data.startswith(b'XHPC') else stats).append(data)
                    self.assertEqual(len(stats),1)
                    self.assertEqual(len(raw),int(recording))
                    if raw:self.assertEqual(raw[0][HEADER.size:],b'\x00\x80\xff\x7f')
                finally:
                    server.close()
                    if path.exists():
                        path.unlink()


class SyntheticSample(unittest.TestCase):
    def test_make_sample_roundtrips_through_validated_loader(self):
        with tempfile.TemporaryDirectory(prefix='synthrec-') as directory:
            path=make_sample(Path(directory)/'rec',seconds=1,freq=80,amplitude=.3)
            samples,index=load_recording(path)
            self.assertEqual(len(samples),48000)
            self.assertEqual(index['bytes'],48000*4)
            self.assertEqual(index['gaps'],[])
            self.assertEqual(index['packet_index'][0]['pcm_sequence'],0)
            source=source_stats(samples)
            self.assertGreater(source['left']['rms'],source['right']['rms'])
            self.assertLess(abs(source['left']['mean_dc']),0.01)
            self.assertLessEqual(source['left']['peak'],.301)

    def test_make_sample_rejects_bad_params_and_existing_dir(self):
        with tempfile.TemporaryDirectory(prefix='synthrec-') as directory:
            existing=Path(directory)/'rec';existing.mkdir()
            with self.assertRaises(FileExistsError):make_sample(existing)
            base=Path(directory)
            for kwargs in (dict(seconds=0),dict(seconds=MAX_SECONDS+1),dict(freq=0),dict(freq=400),dict(amplitude=0),dict(amplitude=1.5)):
                with self.assertRaises(ValueError):
                    make_sample(base/('r'+str(kwargs)),**kwargs)

    def test_loader_accepts_synthetic_eleven_second_recording(self):
        with tempfile.TemporaryDirectory(prefix='pcm-reader-long-') as directory:
            recording = make_sample(Path(directory)/'long', seconds=11, freq=60)
            samples, index = load_recording(recording)
            self.assertEqual(len(samples), 11 * 48000)
            self.assertEqual(index['limit_seconds'], 11)

    def test_stream_source_and_fir_match_compatibility_list_path(self):
        with tempfile.TemporaryDirectory(prefix='pcm-reader-stream-') as directory:
            recording = make_sample(Path(directory)/'stream', seconds=1, freq=73)
            samples, index = load_recording(recording)
            source, source_index = load_recording_source(recording)
            self.assertEqual(source_index, index)
            self.assertEqual(len(source), len(samples))
            self.assertEqual(source_stats(source), source_stats(samples))
            self.assertEqual(list(filter_stream(source, len(source))), filter_pairs(samples))

    def test_loader_rejects_raw_index_and_timestamp_span_over_limits(self):
        with tempfile.TemporaryDirectory(prefix='pcm-reader-limits-') as directory:
            root = Path(directory)
            recording = make_sample(root/'valid')
            raw_path = recording/'haptics.s16le'
            index_path = recording/'haptics-index.json'
            index = json.loads(index_path.read_text())
            valid_raw = raw_path.read_bytes()

            raw_path.write_bytes(b'\0' * (MAX_SECONDS * 48000 * 4 + 1))
            with self.assertRaisesRegex(ValueError, 'bounded'):
                load_recording(recording)

            raw_path.write_bytes(valid_raw)
            index_path.write_text(json.dumps(index) + ' ' * (4 * 1024 * 1024))
            with self.assertRaisesRegex(ValueError, 'bounded'):
                load_recording(recording)

            index_path.write_text(json.dumps(index))
            first, second = index['packet_index'][:2]
            index['packet_index'][1]['monotonic_ns'] = first['monotonic_ns'] + 2_000_000_000
            index_path.write_text(json.dumps(index))
            with self.assertRaisesRegex(ValueError, 'timestamp span'):
                load_recording(recording)

            index['packet_index'] = [index['packet_index'][0]] * (MAX_PACKETS + 1)
            index_path.write_text(json.dumps(index))
            with self.assertRaisesRegex(ValueError, 'oversized packet index'):
                load_recording(recording)

    def test_loader_refuses_symlinked_record_files(self):
        with tempfile.TemporaryDirectory(prefix='pcm-reader-symlink-') as directory:
            root = Path(directory)
            recording = make_sample(root/'valid')
            index_path = recording/'haptics-index.json'
            real_index = root/'index.json'
            index_path.rename(real_index)
            index_path.symlink_to(real_index)
            with self.assertRaisesRegex(ValueError, 'symlinks refused'):
                load_recording(recording)

    def test_loader_rejects_boolean_integer_metadata(self):
        with tempfile.TemporaryDirectory(prefix='pcm-reader-types-') as directory:
            recording = make_sample(Path(directory)/'valid')
            index_path = recording/'haptics-index.json'
            index = json.loads(index_path.read_text())
            index['rate'] = True
            index_path.write_text(json.dumps(index))
            with self.assertRaisesRegex(ValueError, 'invalid, corrupted'):
                load_recording(recording)
            index['rate'] = 48000
            index['packets'] = True
            index_path.write_text(json.dumps(index))
            with self.assertRaisesRegex(ValueError, 'invalid, corrupted'):
                load_recording(recording)

    def test_filter_stream_rejects_invalid_count_and_source_length_changes(self):
        for count in (0, -1, True, 1.5):
            with self.assertRaisesRegex(ValueError, 'positive integer'):
                list(filter_stream([(1, -1)], count))
        with tempfile.TemporaryDirectory(prefix='pcm-reader-mutated-') as directory:
            recording = make_sample(Path(directory)/'recording')
            source, _ = load_recording_source(recording)
            original = (recording/'haptics.s16le').read_bytes()
            (recording/'haptics.s16le').write_bytes(original[:-4] + b'\x01\x00\x01\x00')
            with self.assertRaisesRegex(ValueError, 'recording changed'):
                list(filter_stream(source, len(source)))

    def test_source_stats_reports_dc_offset(self):
        conf=[(1000,1000)]*4800
        stats=source_stats(conf)
        self.assertAlmostEqual(stats['left']['mean_dc'],round(1000/32768,6),places=5)
        self.assertEqual(stats['left']['peak'],round(1000/32768,6))

    def test_cli_make_sample_verify_only_then_convert(self):
        with tempfile.TemporaryDirectory(prefix='synthcli-') as directory:
            rec=Path(directory)/'rec'
            subprocess.run([sys.executable,str(ROOT/'tools/convert_haptic_pcm.py'),
                            '--make-sample',str(rec),'--sample-seconds','1','--sample-freq','60'],
                           check=True,capture_output=True)
            verify=subprocess.run([sys.executable,str(ROOT/'tools/convert_haptic_pcm.py'),
                                   '--recording',str(rec),'--verify-only'],
                                  check=True,capture_output=True,text=True)
            report=json.loads(verify.stdout)
            self.assertIn('source_stats',report);self.assertIn('mapping_preview',report)
            self.assertFalse((Path(directory)/'out').exists())
            subprocess.run([sys.executable,str(ROOT/'tools/convert_haptic_pcm.py'),
                            '--recording',str(rec),'--out',str(Path(directory)/'out'),'--gain','0.03'],
                           check=True,capture_output=True)
            mapping=json.loads((Path(directory)/'out'/'mapping.json').read_text())
            self.assertEqual(mapping['output_frames'],1000)
            self.assertLessEqual(mapping['output_peak'],.06)
            out_bytes=(Path(directory)/'out'/'motor-1khz.f32le').stat().st_size
            self.assertEqual(out_bytes,1000*2*4)


class OfflineMix(unittest.TestCase):
    def test_expiry_replacement_and_stereo(self):
        events = [dict(start_ms=2, duration_ms=20, low=65535, high=0),
                  dict(start_ms=7, duration_ms=3, low=0, high=65535)]
        output, report = mix_grips([(0., 0.)]*24, events, .5)
        self.assertEqual(output[:2], [(0., 0.)]*2)
        self.assertNotEqual(output[3][0], 0)
        self.assertEqual(output[3][1], 0)
        self.assertEqual(output[8][0], 0)
        self.assertNotEqual(output[8][1], 0)
        self.assertEqual(output[10:], [(0., 0.)]*14)
        self.assertEqual(report['rumble_active_frames'], 8)

    def test_muted_rumble_preserves_pcm_and_combined_output_is_capped(self):
        pcm = [(.055, .055)]*8
        events = [dict(start_ms=0, duration_ms=8, low=65535, high=65535)]
        self.assertEqual(mix_grips(pcm, events, 0)[0], pcm)
        output, report = mix_grips(pcm, events, 1)
        self.assertGreater(report['clipped_channel_samples'], 0)
        self.assertTrue(all(abs(v) <= .06 for pair in output for v in pair))

    def test_zero_duration_stops_and_malformed_timeline_is_refused(self):
        event = dict(start_ms=0, duration_ms=20, low=65535, high=0)
        pcm = [(0., 0.)]*10
        stop = dict(event, start_ms=3, duration_ms=0)
        self.assertEqual(mix_grips(pcm, [event, stop], 1)[0][3:], pcm[3:])
        for bad in ([event, event], [dict(event, low=True)], [dict(event, start_ms=10)], {}):
            with self.assertRaises(ValueError):
                mix_grips(pcm, bad, .5)

    def test_cli_verify_does_not_write_and_reports_final_mix_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recording = make_sample(root/'recording')
            timeline = root/'timeline.json'
            timeline.write_text(json.dumps([dict(start_ms=5, duration_ms=10, low=65535, high=0)]))
            result = subprocess.run([sys.executable, str(ROOT/'tools/convert_haptic_pcm.py'), '--recording',
                                     str(recording), '--rumble-timeline', str(timeline), '--rumble-gain', '.5',
                                     '--verify-only'], check=True, capture_output=True, text=True)
            report = json.loads(result.stdout)['mapping_preview']
            self.assertEqual(report['rumble_mix']['rumble_active_frames'], 10)
            self.assertLessEqual(report['output_peak'], .06)
            self.assertEqual(set(root.iterdir()), {recording, timeline})

    def test_offline_rumble_mix_accepts_duration_up_to_recording_limit(self):
        frames = MIX_MAX_SECONDS * 1000
        output, report = mix_grips([(0., 0.)] * frames, [], 0.5)
        self.assertEqual(len(output), frames)
        self.assertEqual(report['rumble_active_frames'], 0)
        with self.assertRaisesRegex(ValueError, 'bounded'):
            mix_grips([(0., 0.)] * (frames + 1), [], 0.5)


if __name__=='__main__':unittest.main()
