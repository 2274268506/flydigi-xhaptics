# SPDX-License-Identifier: GPL-3.0-or-later
"""Saved-result and summary fixtures only; no capture, HID or game testing."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from run_diagnostics import parse_renderers, summarize, recent_runs, read_limited


def log(peak=0, hops=100):
    return f'hops={hops} ticks=120 dropped=0 resets=0 DSP mean=1ms max=2ms queue max=1ms input peak={peak} grip peaks=0/0\n'


def result(physical=True):
    value = {'classification':'fixture only', 'trigger_output':True, 'reports_sent':1250,
             'nonzero_reports':0, 'output_peak':0, 'trigger_output_peak':0,
             'queue':{'source_peak':0,'dropped':0,'expired':0,'underruns':0},
             'trigger_queue':{'source_peak':0,'dropped':0,'expired':0,'underruns':0},
             'cleanup_errors':[], 'stop_reason':'duration_limit', 'ram_unchanged':True,
             'pressure_linked':True,'pressure_muted_reports':1250}
    if physical:value['resolved_device']='/dev/hidraw-fixture'
    return value


class Diagnostic(unittest.TestCase):
    def test_zero_pcm_is_distinct_from_dsp_zero(self):
        record = summarize(result(),log(0)+log(0))
        self.assertEqual(record['diagnosis']['code'],'input_silent')
        self.assertTrue(record['input']['complete'])
        self.assertEqual(record['input']['peak'],0)
        self.assertTrue(any('压力门控' in note for note in record['notes']))
        record = summarize(result(),log(.25)+log(.1))
        self.assertEqual(record['diagnosis']['code'],'dsp_zero')

    def test_missing_nonfinite_and_zero_hop_summaries_are_unknown(self):
        for text in ('',log(0),log(0,0)+log(0),log(0)+log(0)+log(0),log('NaN')+log(0),log('1e999')+log(0)):
            with self.subTest(text=text):
                record=summarize(result(),text)
                self.assertEqual(record['input']['state'],'unknown')
                self.assertFalse(record['input']['complete'])
                self.assertNotEqual(record['diagnosis']['code'],'input_silent')
        record=summarize({})
        self.assertEqual(record['diagnosis']['code'],'insufficient')
        self.assertIsNone(record['queue_anomalies']['underruns'])
        self.assertIsNone(record['output']['grip_peak'])

    def test_shared_log_order_is_not_mapped_to_grip_or_trigger(self):
        text=log(.01)+log(.75)
        self.assertEqual(parse_renderers(text)[0]['input_peak'],.01)
        self.assertEqual(summarize(result(),text)['input']['peak'],.75)
        self.assertEqual(summarize(result(),log(.75)+log(.01))['input']['peak'],.75)

    def test_mix_quantization_and_capture_only_are_separate(self):
        sample=result();sample['queue']['source_peak']=.5
        self.assertEqual(summarize(sample,log(.3)+log(.3))['diagnosis']['code'],'mix_muted')
        sample['output_peak']=.001
        self.assertEqual(summarize(sample,log(.3)+log(.3))['diagnosis']['code'],'quantized_zero')
        sample['nonzero_reports']=10
        self.assertEqual(summarize(sample,log(.3)+log(.3))['diagnosis']['code'],'reports_sent')
        del sample['resolved_device']
        self.assertEqual(summarize(sample,log(.3)+log(.3))['diagnosis']['code'],'dsp_only')
        self.assertFalse(summarize(sample)['recorded_physical_output'])

    def test_errors_take_precedence_over_silence(self):
        for patch in ({'error':'renderer failed'},{'cleanup_errors':['write failed']},
                      {'ram_unchanged':False},{'stop_reason':'audio_stalled'},
                      {'cleanup_unavailable_device_lost':'removed'}):
            sample=dict(result(),**patch)
            report=summarize(sample,log(0)+log(0))
            self.assertEqual(report['diagnosis']['code'],'run_error')
            self.assertEqual(report['input']['state'],'zero')

    def test_queue_and_write_stall_are_not_mechanical_latency(self):
        sample=result();sample['queue']['expired']=2
        sample['hid_write']={'max_us':9000,'mean_us':1000,'writes':1254,'failures':0}
        report=summarize(sample,log(0)+log(0))
        self.assertEqual(report['queue_anomalies']['expired'],2)
        self.assertTrue(any('机械' in note for note in report['notes']))

    def test_recent_records_skip_partial_pending_and_links(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);evidence=root/'evidence';evidence.mkdir()
            valid=evidence/'live-grip-20260101T000000Z';valid.mkdir()
            (valid/'result.json').write_text(json.dumps(result()))
            (valid/'renderer.log').write_text(log(0)+log(0))
            pending=evidence/'live-grip-20260103T000000Z';pending.mkdir()
            broken=evidence/'live-grip-20260102T000000Z';broken.mkdir()
            (broken/'result.json').write_text('{')
            (evidence/'live-grip-20260104T000000Z').symlink_to(valid,target_is_directory=True)
            report=recent_runs(root,1)
            self.assertEqual([r['id'] for r in report['records']],[valid.name])
            self.assertEqual(report['without_result'],[pending.name])
            self.assertEqual(report['warnings'][0]['id'],broken.name)
            self.assertEqual(report['totals']['zero_input_records'],1)
            self.assertIsNone(report['totals']['max_hid_write_us'])
            self.assertFalse(report['records'][0].get('trace'))
            (valid/'renderer.log').unlink()
            self.assertEqual(recent_runs(root,1)['records'][0]['input']['state'],'unknown')

    def test_dsp_stream_arrival_diagnostics_preserve_unknown_fields(self):
        sample=result()
        sample['dsp_stream']={'grip_last_data_age_ms':105.5,'grip_pending_samples':0}
        report=summarize(sample,log(0)+log(0))
        self.assertEqual(report['dsp_stream']['grip_last_data_age_ms'],105.5)
        self.assertEqual(report['dsp_stream']['grip_pending_samples'],0)
        self.assertIsNone(report['dsp_stream']['trigger_last_data_age_ms'])

    def test_write_latency_dynamics_and_clip_are_surfaced(self):
        sample=result()
        sample['queue']['clip_ratio']=0.05
        sample['write_latency']={'writes':1250,'mean_us':1400,'max_us':7200,'over_4ms':3,'over_6ms':1,
                                 'late_frames_gt_4ms':2,'late_after_write_ge_6ms':1}
        sample['dynamics']={'grip':{'peak':0.06,'rms':0.004,'crest_factor_db':23.5,'quantized_zero_ratio':0.55,
                                    'at_cap':125,'at_cap_ratio':0.1,'levels_used':16,'min_delta':-8,'max_delta':7},'trigger':{}}
        sample['pcm_mapping']={'clip_ratio':0.05,'clipped_channel_samples':10,
                               'mapped_channel_samples':200,'shaped_channel_samples':80}
        sample['pcm_consumer']={'accepted':4,'rejected':2,'frames':192,'credential_mismatch':1,
                                'nonzero_packets':1,'age_at_close_ms':27.5,
                                'reject_reasons':{'short_header':1,'credential_mismatch':1}}
        sample['pcm_feed']={'underruns':3}
        report=summarize(sample,log(0)+log(0))
        self.assertEqual(report['write_latency']['max_us'],7200)
        self.assertEqual(report['write_latency']['late_after_write_ge_6ms'],1)
        self.assertEqual(report['dynamics']['grip']['levels_used'],16)
        self.assertEqual(report['dynamics']['grip']['at_cap_ratio'],0.1)
        self.assertEqual(report['dynamics']['grip']['min_delta'],-8)
        self.assertEqual(report['pcm_mapping']['clip_ratio'],0.05)
        self.assertEqual(report['pcm_mapping']['clipped_channel_samples'],10)
        self.assertEqual(report['pcm_consumer']['credential_mismatch'],1)
        self.assertEqual(report['pcm_consumer']['reject_reasons']['short_header'],1)
        self.assertEqual(report['pcm_consumer']['underruns'],3)
        self.assertEqual(report['pcm_consumer']['age_at_close_ms'],27.5)
        self.assertIsNone(report['dynamics']['trigger']['peak'])
        self.assertEqual(report['clip_ratio']['grip'],0.05)
        self.assertTrue(any('≥6 ms' in note or '慢写' in note for note in report['notes']))

    def test_totals_include_latency_and_session_resources(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);evidence=root/'evidence';evidence.mkdir()
            run=evidence/'live-grip-20260101T000000Z';run.mkdir()
            sample=result()
            sample['write_latency']={'max_us':7200,'late_after_write_ge_6ms':2,'over_6ms':1}
            (run/'result.json').write_text(json.dumps(sample)); (run/'renderer.log').write_text(log(0)+log(0))
            sid='supervisor-20260101T000000.000000Z-abcdefabcdef';sd=evidence/sid;sd.mkdir()
            (sd/'manifest.json').write_text(json.dumps({'id':sid,'profile_path':'x','profile':{'name':'n'},'options':{'run':True}}))
            (sd/'summary.json').write_text(json.dumps({'session_id':sid,'status':'stopped',
                                                       'child_cpu_s_sum':12.5,'max_child_rss_kb':40960}))
            report=recent_runs(root,1)
            self.assertEqual(report['totals']['max_write_latency_us'],7200)
            self.assertEqual(report['totals']['late_after_slow_write_total'],2)
            self.assertEqual(report['resource_totals']['max_child_cpu_s_sum'],12.5)
            self.assertEqual(report['resource_totals']['max_child_rss_kb'],40960)

    def test_read_bounds_and_limits(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'log';p.write_text('x'*10)
            self.assertEqual(read_limited(p,5,tail=True),'xxxxx')
            with self.assertRaises(ValueError):read_limited(p,5)
        for limit in (0,25,True,1.5):
            with self.assertRaises(ValueError):recent_runs(limit=limit)


if __name__ == '__main__':unittest.main()
