#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read bounded saved run summaries. Never captures audio or opens a device."""
import argparse
import datetime
import heapq
import json
import math
from pathlib import Path
import re
from session_record import recent_sessions

ROOT = Path(__file__).resolve().parents[1]
MAX_RESULT_BYTES = 8 * 1024 * 1024
MAX_LOG_BYTES = 128 * 1024
NUMBER = r'(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'
SUMMARY = re.compile(r'hops=(\d+) ticks=(\d+) dropped=(\d+) resets=(\d+).*?'
                     r'input peak=(' + NUMBER + r') grip peaks=(' + NUMBER + r')/(' + NUMBER + r')')


def number(value):
    return value if (not isinstance(value, bool) and isinstance(value, (int, float))
                     and math.isfinite(value) and value >= 0) else None


def mapping(value):
    return value if isinstance(value, dict) else {}


def signed(value):
    return value if (not isinstance(value, bool) and isinstance(value, (int, float))
                     and math.isfinite(value)) else None


def dynamics_view(value):
    return {'peak': number(value.get('peak')), 'rms': number(value.get('rms')),
            'crest_factor_db': number(value.get('crest_factor_db')),
            'at_cap': number(value.get('at_cap')),
            'at_cap_ratio': number(value.get('at_cap_ratio')),
            'quantized_zero_ratio': number(value.get('quantized_zero_ratio')),
            'levels_used': number(value.get('levels_used')),
            'min_delta': signed(value.get('min_delta')), 'max_delta': signed(value.get('max_delta'))}


def signal_state(values, expected):
    known = [value for value in values if value is not None]
    if any(value > 0 for value in known):
        return 'nonzero'
    return 'zero' if len(known) == expected else 'unknown'


def parse_renderers(text):
    summaries = []
    for match in SUMMARY.finditer(text):
        values = [float(value) for value in match.groups()[4:]]
        if all(number(value) is not None for value in values):
            summaries.append(dict(zip(('hops', 'ticks', 'dropped', 'resets'),
                                      map(int, match.groups()[:4])),
                                  input_peak=values[0], dsp_peaks=values[1:]))
    return summaries


def summarize(result, renderer_log='', run_id='unknown'):
    if not isinstance(result, dict):
        raise ValueError('Run result must be an object')
    expected = 2 if result.get('trigger_output') is True else 1
    renderers = parse_renderers(renderer_log)
    # Both workers share a log. Completion order does not identify which DSP
    # produced a summary. Report every summary without assigning a motor side.
    active = [item for item in renderers if item['hops'] > 0]
    input_peaks = [item['input_peak'] for item in active]
    queues = [mapping(result.get('queue'))]
    if expected == 2:
        queues.append(mapping(result.get('trigger_queue')))
    dsp_peaks = [number(queue.get('source_peak')) for queue in queues]
    output_peaks = [number(result.get('output_peak'))]
    if expected == 2:
        output_peaks.append(number(result.get('trigger_output_peak')))
    raw_state = signal_state(input_peaks, expected)
    dsp_state = signal_state(dsp_peaks, expected)
    output_state = signal_state(output_peaks, expected)
    reports = number(result.get('reports_sent'))
    nonzero = number(result.get('nonzero_reports'))
    physical = isinstance(result.get('resolved_device'), str) and reports is not None and reports > 0
    cleanup = result.get('cleanup_errors')
    error = result.get('error')
    ram = result.get('ram_unchanged')
    reason = result.get('stop_reason')
    abnormal = bool(error or cleanup or ram is False or result.get('cleanup_unavailable_device_lost') or
                    reason in ('scheduler_late', 'audio_stalled', 'trigger_audio_stalled',
                               'trigger_renderer_eof', 'pressure_input_lost'))
    notes = []
    if len(active) != expected:
        notes.append('渲染器输入汇总缺失或条数不符；缺失数值不能视为零。')
    if len(renderers) > 1:
        notes.append('两路渲染器共享日志，汇总按完成顺序记录，不能据顺序归属握把或扳机。')
    if abnormal:
        code, title = 'run_error', '运行或清理异常'
        explanation = '先检查结束原因、错误和 RAM 状态；未把此次记录判为正常运行。'
    elif raw_state == 'zero':
        code, title = 'input_silent', '采集到的音频为零'
        explanation = '完整输入汇总为零；尚不能区分游戏静音、暂停或 PipeWire 路由异常，增加增益不能恢复零输入。'
    elif raw_state == 'nonzero' and dsp_state == 'zero':
        code, title = 'dsp_zero', '采集有声音，DSP 输出为零'
        explanation = '检查音频频段、所选预设及自动增益；这条记录不能证明马达有输出。'
    elif dsp_state == 'nonzero' and output_state == 'zero':
        code, title = 'mix_muted', 'DSP 有输出，混合后为零'
        explanation = '检查压力联动、扳机路由和门控状态；末帧行程不代表整轮操作。'
    elif output_state == 'nonzero' and physical and nonzero == 0:
        code, title = 'quantized_zero', '浮点有输出，线级报告仍为中性'
        explanation = '非零浮点样本可能在整数编码后归零，不能据此宣称有实际震感。'
    elif output_state == 'nonzero' and physical and nonzero is not None and nonzero > 0:
        code, title = 'reports_sent', '已写入非中性触觉报告'
        explanation = '主机报告有输出；实际震感与停止后是否安静仍需用户确认。'
    elif output_state == 'nonzero' and not physical:
        code, title = 'dsp_only', 'DSP 有输出，本条未记录物理输出'
        explanation = '采集或离线链路结果不能当作手柄实测。'
    else:
        code, title = 'insufficient', '现有数据不足以定位'
        explanation = '缺少输入汇总或完整输出计数，不据缺失字段推断静音或运行成功。'
    if expected == 2 and result.get('pressure_linked') is True and reports and \
            number(result.get('pressure_muted_reports')) == reports:
        notes.append('本轮扳机全程被压力门控静音；使用扳机触觉需要扣动 L2/R2，此门控不等同于握把静音。')
    anomalies = {}
    for key in ('dropped', 'expired', 'underruns'):
        values = [number(queue.get(key)) for queue in queues]
        anomalies[key] = sum(values) if all(value is not None for value in values) else None
    if any(anomalies.values()):
        notes.append('马达队列存在丢弃、过期或欠载，需结合轮次检查。')
    voice = mapping(result.get('voice_gate_stats'))
    updates = number(voice.get('updates'))
    if result.get('voice_vad') is True and updates and number(voice.get('engaged_windows')) == 0:
        notes.append('人声检测有更新但本轮未触发衰减；不能据此判定没有人声。可检查声音来源和检测档位。')
    write = mapping(result.get('hid_write'))
    write_max = number(write.get('max_us'))
    if write_max is not None and write_max > 8000:
        notes.append('记录中单次 HID 写耗时超过 8 ms 输出周期；这不是音频到机械的延迟测量。')
    latency = mapping(result.get('write_latency'))
    latency_over6 = number(latency.get('over_6ms'))
    latency_late = number(latency.get('late_after_write_ge_6ms'))
    if latency_over6 is not None and latency_over6 > 0:
        notes.append('有单次 HID 写 ≥6 ms（占 8 ms 周期 ≥75%）；可结合是否隔离写入评估。')
    if latency_late is not None and latency_late > 0:
        notes.append('出现“慢写(≥6 ms)后下一帧迟到”的计数；隔离 HID 写前先复核数据（相关，非因果）。')
    return {'id': run_id, 'classification': result.get('classification', '未标注'),
            'supervisor_session_id': result.get('supervisor_session_id'), 'supervisor_cycle': result.get('supervisor_cycle'),
            'label': result.get('user_label', '未标注'), 'target': mapping(result.get('target')),
            'recorded_physical_output': physical, 'diagnosis': {'code': code, 'title': title, 'explanation': explanation},
            'input': {'state': raw_state, 'peak': max(input_peaks) if input_peaks else None,
                      'summaries_found': len(active), 'summaries_expected': expected,
                      'complete': len(active) == expected, 'source': 'renderer.log input peak; before DSP'},
            'dsp': {'state': dsp_state, 'grip_peak': dsp_peaks[0],
                    'trigger_peak': dsp_peaks[1] if expected == 2 else None,
                    'source': 'result.queue.source_peak; after DSP, before output mix'},
            'output': {'state': output_state, 'grip_peak': output_peaks[0],
                       'trigger_peak': output_peaks[1] if expected == 2 else None,
                       'reports': reports, 'nonzero_reports': nonzero},
            'stop_reason': reason, 'error': error, 'cleanup_errors': cleanup,
            'ram_unchanged': ram if isinstance(ram, bool) else None,
            'elapsed_ms': number(result.get('elapsed_ms')), 'queue_anomalies': anomalies,
            'max_host_lateness_ms': number(result.get('max_host_lateness_ms')),
            'hid_write': {key: number(write.get(key)) for key in ('writes', 'max_us', 'mean_us', 'failures')},
            'write_latency': {key: number(latency.get(key)) for key in (
                'writes', 'mean_us', 'max_us', 'over_4ms', 'over_6ms',
                'late_frames_gt_4ms', 'late_after_write_ge_6ms')},
            'dynamics': {'grip': dynamics_view(mapping(mapping(result.get('dynamics')).get('grip'))),
                         'trigger': dynamics_view(mapping(mapping(result.get('dynamics')).get('trigger')))},
            'clip_ratio': {'grip': number(mapping(result.get('queue')).get('clip_ratio')),
                           'trigger': (number(mapping(result.get('trigger_queue')).get('clip_ratio'))
                                       if expected == 2 else None)},
            'pcm_mapping': {'clip_ratio': number(mapping(result.get('pcm_mapping')).get('clip_ratio')),
                            'clipped_channel_samples': number(mapping(result.get('pcm_mapping')).get('clipped_channel_samples')),
                            'mapped_channel_samples': number(mapping(result.get('pcm_mapping')).get('mapped_channel_samples')),
                            'shaped_channel_samples': number(mapping(result.get('pcm_mapping')).get('shaped_channel_samples'))},
            'dsp_stream': {key: number(mapping(result.get('dsp_stream')).get(key))
                           for key in ('grip_last_data_age_ms', 'trigger_last_data_age_ms',
                                       'grip_pending_samples', 'trigger_pending_samples')},
            'pcm_consumer': {**{key: number(mapping(result.get('pcm_consumer')).get(key))
                             for key in ('accepted', 'rejected', 'frames', 'credential_mismatch',
                                         'nonzero_packets', 'age_at_close_ms')},
                             'reject_reasons': {key: number(mapping(mapping(result.get('pcm_consumer')).get('reject_reasons')).get(key))
                                                for key in ('short_header', 'credential_mismatch',
                                                            'invalid_identity_format_or_freshness',
                                                            'truncated_datagram_or_credentials')},
                             'underruns': number(mapping(result.get('pcm_feed')).get('underruns'))},
            'output_at_cap_ratio': {'grip': number(mapping(result.get('queue')).get('output_at_cap_ratio')),
                                    'trigger': number(mapping(result.get('trigger_queue')).get('output_at_cap_ratio'))
                                    if expected == 2 else None},
            'clip_scope': 'scaled DSP sample pairs before shaping; output_at_cap_ratio is after shaping',
            'pressure_muted_reports': number(result.get('pressure_muted_reports')),
            'native_rumble_mode': result.get('native_rumble_mode', 'off'),
            'peak_shaping': result.get('peak_shaping', 'hard'),
            'voice_filter_profile': result.get('voice_filter_profile', 'balanced'),
            'voice_gate_stats': mapping(result.get('voice_gate_stats')),
            'native_rumble': mapping(result.get('native_rumble')),
            'renderer_summaries': renderers, 'notes': notes, 'abnormal': abnormal}


def read_limited(path, maximum, tail=False):
    if path.is_symlink():
        raise ValueError('拒绝读取符号链接记录')
    with path.open('rb') as file:
        if tail:
            file.seek(0, 2)
            file.seek(max(0, file.tell() - maximum))
        raw = file.read(maximum + 1)
        if len(raw) > maximum:
            raise ValueError('记录超过诊断读取上限')
        return raw.decode('utf-8', errors='replace')


def recent_runs(root=ROOT, limit=12):
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 24:
        raise ValueError('limit must be within 1..24')
    evidence = Path(root).resolve() / 'evidence'
    candidates = heapq.nlargest(64, (p for p in evidence.glob('live-grip-*')
                                    if p.is_dir() and not p.is_symlink()), key=lambda p: p.name)
    records, pending, warnings = [], [], []
    for directory in candidates:
        if len(records) >= limit:
            break
        result_path = directory / 'result.json'
        if not result_path.exists():
            pending.append(directory.name)  # May also be an abandoned older run.
            continue
        try:
            result = json.loads(read_limited(result_path, MAX_RESULT_BYTES))
            log = directory / 'renderer.log'
            text = read_limited(log, MAX_LOG_BYTES, tail=True) if log.exists() else ''
            record = summarize(result, text, directory.name)
            record['result_path'] = str(result_path.relative_to(Path(root).resolve()))
            record['completed_at_utc'] = datetime.datetime.fromtimestamp(
                result_path.stat().st_mtime, datetime.timezone.utc).isoformat()
            records.append(record)
        except (OSError, ValueError, OverflowError) as exc:
            warnings.append({'id': directory.name, 'message': '记录无法完整读取（可能尚在写入）：' + str(exc)})
    sessions = recent_sessions(evidence)
    session_records = sessions.get('records', [])
    cpu_known = [number(mapping(r.get('summary')).get('child_cpu_s_sum')) for r in session_records]
    rss_known = [number(mapping(r.get('summary')).get('max_child_rss_kb')) for r in session_records]
    cpu_known = [value for value in cpu_known if value is not None]
    rss_known = [value for value in rss_known if value is not None]
    return {'records': records, 'without_result': pending, 'warnings': warnings,
            'sessions': sessions,
            'resource_totals': {'max_child_cpu_s_sum': max(cpu_known) if cpu_known else None,
                                'max_child_rss_kb': max(rss_known) if rss_known else None,
                                'scope': 'from supervisor summary.json; subtree CPU (RUSAGE_CHILDREN) and sampled RSS'},
            'scope': 'recent saved runs only; not live meters, session uptime or full long-duration acceptance',
            'totals': {'records': len(records), 'physical_records': sum(r['recorded_physical_output'] for r in records),
                       'abnormal_records': sum(r['abnormal'] for r in records),
                       'zero_input_records': sum(r['input']['state'] == 'zero' for r in records),
                       'max_hid_write_us': max((r['hid_write']['max_us'] for r in records
                                                if r['hid_write']['max_us'] is not None), default=None),
                       'max_write_latency_us': max((r['write_latency']['max_us'] for r in records
                                                    if r['write_latency']['max_us'] is not None), default=None),
                       'late_after_slow_write_total': sum((r['write_latency']['late_after_write_ge_6ms'] or 0)
                                                          for r in records)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', type=int, default=12)
    args = parser.parse_args()
    try:
        report = recent_runs(limit=args.limit)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
