#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Summarize a saved feedback/PCM observation directory into one verdict.

Reads only the already-saved summary.json, events.jsonl and (if present) the
haptic index. It never connects to a socket, opens Moonlight, records audio or
touches a controller. The goal is to distinguish, without re-running:
  * observation never started (preparation timeout / interrupted before start)
  * an explicit but empty observation window (accepted==0, no diagnostics)
  * feedback that arrived but was rejected (pcm_blocked / diagnostic reasons)
  * feedback that passed (pcm_observed) and any bounded recording continuity
"""
import argparse
import json
from pathlib import Path

# Reason codes the client can emit for a statistics/diagnostic receiver.
from safety_limits import SAMPLE_CAP as TRIGGER_CAP  # project safety ceiling for trigger samples
KNOWN_REASONS = (
    'slot_registered', 'receiver_unavailable', 'disabled', 'invalid_payload',
    'registry_busy', 'unregistered_slot', 'ambiguous_slot', 'duplicate_sequence',
    'out_of_order_sequence', 'slot_removed', 'session_reset',
    'already_registered', 'unknown_removal', 'invalid_instance',
)
# Reasons that describe lifecycle/information, not a rejected PCM packet.
INFORMATIONAL_REASONS = {'slot_registered', 'slot_removed', 'session_reset', 'already_registered'}


def _load_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def diagnose(reason_order):
    """Qualitative hypotheses from the chronological order of rejection reasons.

    Counts alone say how often; order says what happened first (e.g. a session
    reset before any registration). Returns rank-ordered hints, not certainty.
    """
    if not reason_order:
        return []
    seen = set(reason_order)
    first = {}
    for index, reason in enumerate(reason_order):
        first.setdefault(reason, index)
    hints = []

    def add(score, text):
        hints.append((score, text))

    registered_at = first.get('slot_registered')
    if 'unregistered_slot' in seen and registered_at is None:
        add(90, "No slot_registered before PCM arrived: registerPcmSlot likely never "
                "succeeded for this player (opt-in/slot mismatch), so every callback hit "
                "unregistered_slot. Check that the advertised player equals the callback slot.")
    if 'session_reset' in seen and registered_at is not None and first['session_reset'] < registered_at:
        add(70, "A session_reset appeared before the first slot_registered: arrival "
                "registration may have been wiped by a reset ordering; verify registration "
                "happens after the reset for this client build.")
    if 'ambiguous_slot' in seen or 'already_registered' in seen:
        add(65, "Ambiguity/duplicate-owner reasons present: more than one live instance shared "
                "this player (merged single-controller mode or repeated registrations). Only one "
                "physical controller per exported player is supported.")
    if 'duplicate_sequence' in seen or 'out_of_order_sequence' in seen:
        add(55, "Sequence reasons present: packets repeated or moved backwards for this slot, "
                "often a stale/duplicated stream after reconnect. Check slot generation resets.")
    if 'registry_busy' in seen:
        add(45, "registry_busy present: the receive callback lost a try-lock race against a "
                "hotplug/session operation. Bursty, not necessarily every packet; correlate "
                "with connect/hotplug timing.")
    if 'receiver_unavailable' in seen or 'disabled' in seen:
        add(40, "receiver_unavailable/disabled present: the private socket or opt-in flags were "
                "not ready, so capability registration was refused. Re-check client env and "
                "socket path/permissions.")
    if 'unknown_removal' in seen or 'slot_removed' in seen:
        add(30, "removal reasons present: unregister ran without a matching registration "
                "(stale device-removed event). Verify instance-id matches register/unregister.")
    hints.sort(reverse=True)
    return [{'confidence': score, 'hypothesis': text} for score, text in hints]


def summarize(directory):
    directory = Path(directory)
    summary = _load_json(directory / 'summary.json') or {}
    reasons = {}
    reason_order = []
    adaptive_characters = {}
    adaptive_max = {}
    adaptive_errors = []
    render_peak = {}
    events = 0
    log_truncated = False
    log = directory / 'events.jsonl'
    if log.exists():
        with log.open() as handle:
            lines = handle.readlines()
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            events += 1
            reason = event.get('reason')
            if event.get('kind') == 'pcm_diagnostic' and reason in KNOWN_REASONS:
                reasons[reason] = reasons.get(reason, 0) + 1
                reason_order.append(reason)
            if event.get('kind') == 'adaptive':
                preview = event.get('trigger_preview')
                if isinstance(preview, dict):
                    for side in ('left', 'right'):
                        info = preview.get(side)
                        if isinstance(info, dict):
                            character = info.get('character') or 'unknown'
                            adaptive_characters[character] = adaptive_characters.get(character, 0) + 1
                            level = info.get('level')
                            if isinstance(level, (int, float)) and not isinstance(level, bool):
                                key = side + '_max_level'
                                adaptive_max[key] = max(adaptive_max.get(key, 0.0), float(level))
                if event.get('trigger_preview_error'):
                    adaptive_errors.append(event['trigger_preview_error'])
                if isinstance(preview, dict):
                    # Offline estimate only: the observer records no press state,
                    # so each side is assumed fully pressed (upper bound).
                    for side in ('left', 'right'):
                        info = preview.get(side)
                        if isinstance(info, dict) and isinstance(info.get('level'), (int, float)) \
                                and not isinstance(info.get('level'), bool):
                            lvl = max(0.0, min(1.0, float(info['level'])))
                            est = round(lvl * TRIGGER_CAP, 6)
                            render_peak[side] = max(render_peak.get(side, 0.0), est)

    render_peak_ready = {k: round(v, 6) for k, v in render_peak.items()}
    # Truncation is recorded by the writer as omitted-line count; a finished
    # observer_summary event alone is normal and does not mean truncation.
    log_truncated = int(summary.get('events_log_omitted') or 0) > 0
    started = summary.get('observation_started')
    stop_reason = summary.get('stop_reason')
    accepted = summary.get('accepted')
    blocked = summary.get('pcm_blocked')
    observed = summary.get('pcm_observed')
    diag = summary.get('pcm_diagnostic_samples') or reasons
    # Lifecycle/informational reasons do not by themselves mean a packet was
    # rejected; only the remainder (unregistered_slot, ambiguous_slot, sequence,
    # lock, receiver/disabled, unknown_removal, invalid_*) is a rejection.
    rejection_reasons = {k: v for k, v in (diag or {}).items() if k not in INFORMATIONAL_REASONS}
    registered = 'slot_registered' in (diag or {}) or 'already_registered' in (diag or {})

    verdict = None
    advice = None
    if not summary:
        verdict = 'missing_summary'
        advice = 'No summary.json; this directory is not a completed observation.'
    elif started is not True:
        verdict = 'never_started'
        advice = ('Observation never began (' + str(stop_reason) + '). This is NOT a '
                  'zero-feedback result; re-run and press Enter or trigger feedback once.')
    elif rejection_reasons:
        verdict = 'rejected_with_reasons'
        advice = ('Feedback reached the receiver but was rejected. Use the reason counts '
                  'to locate slot/sequence/lock cause; do not loosen admission yet.')
    elif registered and accepted == 0 and not observed:
        verdict = 'registered_but_no_pcm'
        advice = ('The selected-slot PCM receiver registered but the observation window '
                  'received no feedback at all. This is NOT a rejection; check host family/'
                  'app config, game DualSense support and connection-level PCM negotiation.')
    elif blocked and not observed:
        verdict = 'blocked_without_reasons'
        advice = ('PCM callbacks were intercepted but no diagnostics were enabled. '
                  'Re-run with --pcm-diagnostics to capture the rejection reason.')
    elif accepted == 0 and not observed:
        verdict = 'observed_empty'
        advice = ('An explicit observation window received no feedback at all. Check '
                  'client build/env pairing, controller presence, host PCM negotiation '
                  'and game support; do not infer gain or capability success.')
    elif observed:
        verdict = 'pcm_observed'
        advice = ('PCM exceeded the blocking path. Check nonzero packets/samples and peaks; '
                  'record continuity is separate from feel.')
    else:
        verdict = 'other_feedback_only'
        advice = ('Only legacy rumble/trigger feedback was observed; no native PCM.')

    recording = summary.get('pcm_recording')
    record_state = None
    if isinstance(recording, dict):
        record_state = {
            'frames': recording.get('frames'),
            'bytes': recording.get('bytes'),
            'continuous_sequences': recording.get('continuous_sequences'),
            'gaps': len(recording.get('gaps') or []),
            'rejected': recording.get('rejected'),
            'limited_packets': recording.get('limited_packets'),
            'path': recording.get('path'),
        }

    return {
        'directory': str(directory),
        'verdict': verdict,
        'advice': advice,
        'observation': {
            'started': started,
            'started_by': summary.get('started_by'),
            'stop_reason': stop_reason,
            'waited_seconds': summary.get('waited_seconds'),
            'observed_seconds': summary.get('observed_seconds'),
        },
        'counts': {
            'accepted': accepted,
            'rejected': summary.get('rejected'),
            'pcm_blocked': blocked,
            'pcm_observed': observed,
            'pcm_diagnostic': summary.get('pcm_diagnostic'),
            'pcm_frames': summary.get('pcm_frames'),
            'pcm_nonzero_packets': summary.get('pcm_nonzero_packets'),
            'pcm_nonzero_samples': summary.get('pcm_nonzero_samples'),
            'pcm_peak_left': summary.get('pcm_peak_left'),
            'pcm_peak_right': summary.get('pcm_peak_right'),
        },
        'diagnostic_reasons': diag,
        'adaptive': {'characters': adaptive_characters,
                     'max_level': {k: round(v, 4) for k, v in adaptive_max.items()},
                     'errors': adaptive_errors[:5], 'error_count': len(adaptive_errors),
                     'render_peak_estimate': render_peak_ready,
                     'note': 'decoded preview only; no trigger samples emitted and no press state'},
        'rejection_reasons': rejection_reasons,
        'registered': registered,
        'diagnostic_order': reason_order,
        'diagnosis': diagnose(reason_order),
        'events_read': events,
        'log_truncated': log_truncated,
        'recording': record_state,
        'scope': 'reads saved evidence only; no socket, client, audio, HID or motor access',
    }


def render_text(result):
    lines = [f"目录: {result['directory']}", f"结论: {result['verdict']}",
             f"建议: {result['advice']}", f"观察: {json.dumps(result['observation'], ensure_ascii=False)}",
             f"计数: {json.dumps(result['counts'], ensure_ascii=False)}"]
    if result['diagnostic_reasons']:
        lines.append('拒绝原因: ' + json.dumps(result['diagnostic_reasons'], ensure_ascii=False))
        lines.append('原因首次顺序: ' + ', '.join(result.get('diagnostic_order', [])))
    if result['diagnosis']:
        lines.append('根因假设（定性，按置信度）:')
        for hint in result['diagnosis']:
            lines.append(f"  [{hint['confidence']}] {hint['hypothesis']}")
    adaptive = result.get('adaptive') or {}
    if adaptive.get('characters') or adaptive.get('error_count'):
        lines.append('自适应扳机预览: ' + json.dumps(
            {'characters': adaptive.get('characters'), 'max_level': adaptive.get('max_level'),
             'render_peak_estimate': adaptive.get('render_peak_estimate'),
             'errors': adaptive.get('error_count')}, ensure_ascii=False))
    if result['recording']:
        lines.append('记录: ' + json.dumps(result['recording'], ensure_ascii=False))
    if result['log_truncated']:
        lines.append('注意: events.jsonl 已达 1 MiB 上限，逐包日志被省略，完整计数见 summary.json。')
    return '\n'.join(lines)


SEVERITY = {'pcm_observed': 0, 'other_feedback_only': 1, 'registered_but_no_pcm': 2,
            'observed_empty': 3, 'rejected_with_reasons': 4,
            'blocked_without_reasons': 5, 'never_started': 6, 'missing_summary': 7}


def _row(result):
    counts = result['counts']
    rec = result['recording'] or {}
    return {
        'directory': Path(result['directory']).name,
        'verdict': result['verdict'],
        'started': result['observation']['started'],
        'accepted': counts.get('accepted'),
        'pcm_blocked': counts.get('pcm_blocked'),
        'pcm_observed': counts.get('pcm_observed'),
        'pcm_nonzero_packets': counts.get('pcm_nonzero_packets'),
        'diagnostic_reasons': result.get('diagnostic_reasons') or {},
        'recording_continuous': rec.get('continuous_sequences'),
        'recording_frames': rec.get('frames'),
    }


def scan(root):
    """Summarize every saved pcm-observation-* directory under root, oldest first."""
    root = Path(root)
    rows = []
    for directory in sorted(root.glob('pcm-observation-*')):
        if directory.is_dir():
            rows.append(_row(summarize(directory)))
    counts = {}
    for row in rows:
        counts[row['verdict']] = counts.get(row['verdict'], 0) + 1
    worst = max((SEVERITY.get(row['verdict'], 9) for row in rows), default=None)
    return {
        'root': str(root), 'sessions': len(rows), 'rows': rows,
        'verdict_counts': counts,
        'worst_verdict': (next((v for v, s in SEVERITY.items() if s == worst), None)
                          if worst is not None else None),
        'scope': 'scans saved pcm-observation-* only; oldest first; no device/socket access',
    }


def render_scan(result):
    lines = [f"根目录: {result['root']}  会话数: {result['sessions']}",
             f"结论分布: {json.dumps(result['verdict_counts'], ensure_ascii=False)}",
             f"最差结论: {result['worst_verdict']}",
             '时间序表:']
    for row in result['rows']:
        diag = ','.join(f"{k}:{v}" for k, v in sorted((row['diagnostic_reasons'] or {}).items()))
        lines.append(f"  - {row['directory']}: {row['verdict']}  started={row['started']} "
                     f"accepted={row['accepted']} blocked={row['pcm_blocked']} "
                     f"observed={row['pcm_observed']} nonzero_pkt={row['pcm_nonzero_packets']} "
                     f"rec_cont={row['recording_continuous']} frm={row['recording_frames']}"
                     + (f" diag=[{diag}]" if diag else ''))
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('directory', type=Path, nargs='?', help='A saved pcm-observation-* directory')
    parser.add_argument('--scan', type=Path, help='Scan this root for pcm-observation-* (default evidence/)')
    parser.add_argument('--json', action='store_true', help='Print machine-readable JSON')
    args = parser.parse_args()
    if args.scan is not None:
        if not args.scan.is_dir():
            parser.error('not a directory: ' + str(args.scan))
        result = scan(args.scan)
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render_scan(result))
        return
    if args.directory is None:
        parser.error('need a directory or --scan ROOT')
    if not args.directory.is_dir():
        parser.error('not a directory: ' + str(args.directory))
    result = summarize(args.directory)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render_text(result))


if __name__ == '__main__':
    main()
