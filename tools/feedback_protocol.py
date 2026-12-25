# SPDX-License-Identifier: GPL-3.0-or-later
"""Validation of Moonlight feedback events, independent of observation and output."""
import json
import os


PCM_DIAGNOSTIC_REASONS = {'slot_registered','receiver_unavailable','disabled','invalid_payload',
    'registry_busy','unregistered_slot','ambiguous_slot','duplicate_sequence','out_of_order_sequence',
    'slot_removed','session_reset','already_registered','unknown_removal','invalid_instance'}


def local_uid():
    # Windows verifies the named pipe peer against the launched child PID.
    return None if os.name == 'nt' else os.getuid()


def validate_event(raw, uid, pid, player, now_ns, sequences):
    if uid != local_uid():
        raise ValueError('foreign feedback uid')
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get('schema') != 1 or data.get('event') != 'moonlight_feedback':
        raise ValueError('invalid feedback schema')
    if data.get('kind') not in ('grip','trigger','adaptive','adaptive_blocked','pcm_blocked','pcm_observed','pcm_diagnostic','speaker_blocked',
                              'steam_blocked','settings_blocked') or data.get('physical_forwarded') is not False:
        raise ValueError('unexpected feedback kind or forwarding state')
    for field, low, high in (('low',0,65535),('high',0,65535),('player',0,15),
                              ('duration_ms',0,30000),('sequence',1,2**63-1),('monotonic_ns',1,2**63-1),('pid',1,2**31-1)):
        value = data.get(field)
        if type(value) is not int or not low <= value <= high:
            raise ValueError('invalid feedback '+field)
    if data['pid'] != pid or data['player'] != player:
        raise ValueError('feedback sender/player mismatch')
    if not 0 <= now_ns-data['monotonic_ns'] <= 250_000_000:
        raise ValueError('stale or future feedback')
    if data['sequence'] <= sequences.get(pid, 0):
        raise ValueError('feedback replay')
    if data['kind'] == 'adaptive':
        if data['low'] or data['high'] or data['duration_ms']:
            raise ValueError('adaptive metadata must not carry amplitudes')
        for key, low, high in (('valid_flags',0,255),('left_type',0,255),('right_type',0,255)):
            if type(data.get(key)) is not int or not low <= data[key] <= high:
                raise ValueError('invalid adaptive '+key)
        for key in ('left_hex','right_hex'):
            value=data.get(key)
            if not isinstance(value,str) or len(value)!=20 or any(c not in '0123456789abcdef' for c in value):
                raise ValueError('invalid adaptive payload '+key)
        return data
    if data['kind'] == 'pcm_diagnostic':
        if (data.get('reason') not in PCM_DIAGNOSTIC_REASONS or data.get('sample_limit') != 4
                or data['low'] or data['high'] or data['duration_ms']):
            raise ValueError('invalid PCM diagnostic reason or amplitudes')
        for key, low, high in (('reason_sample',1,4),('owners',0,2**32-1),
                              ('slot_generation',0,2**64-1),('received_pcm_sequence',0,2**32-1),
                              ('previous_pcm_sequence',0,2**32-1)):
            if type(data.get(key)) is not int or not low <= data[key] <= high:
                raise ValueError('invalid PCM diagnostic '+key)
        if any(key in data for key in ('pcm','samples','payload')):
            raise ValueError('raw PCM not permitted in diagnostics')
    if data['kind'] == 'pcm_observed':
        if data.get('pcm_format') != 's16le' or data.get('pcm_rate') != 48000 or data.get('pcm_channels') != 2:
            raise ValueError('unexpected PCM statistics format')
        for key, low, high in (('pcm_frames',1,240),('pcm_sequence',0,2**32-1),
                              ('slot_generation',1,2**63-1),('peak_left',0,32768),('peak_right',0,32768),
                              ('rms_left',0,32768),('rms_right',0,32768),('nonzero_samples',0,480)):
            value=data.get(key)
            if type(value) is not int or not low <= value <= high:
                raise ValueError('invalid PCM statistics '+key)
        if (data['duration_ms'] != 0 or data['low'] or data['high']
                or data['nonzero_samples'] > 2*data['pcm_frames']
                or data['rms_left'] > data['peak_left'] or data['rms_right'] > data['peak_right']):
            raise ValueError('inconsistent PCM statistics')
        if any(key in data for key in ('pcm','samples','payload')):
            raise ValueError('raw PCM not permitted on the statistics endpoint')
    sequences[pid] = data['sequence']
    return data


def validate_grip_event(raw, uid, pid, player, now_ns, sequences):
    event = validate_event(raw, uid, pid, player, now_ns, sequences)
    if event['kind'] != 'grip':
        return None
    return {**event, 'expiry_monotonic_ns': event['monotonic_ns'] + min(event['duration_ms'], 250) * 1_000_000}


def rejection_reason(error):
    return {'stale or future feedback': 'rumble_stale_or_future',
            'feedback replay': 'rumble_replay',
            'feedback sender/player mismatch': 'rumble_sender_or_player',
            'unexpected feedback kind or forwarding state': 'rumble_kind_or_forwarding',
            'foreign feedback uid': 'rumble_foreign_uid'}.get(str(error), 'invalid_rumble_event')
