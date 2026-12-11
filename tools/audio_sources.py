# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit playback/sink metadata selection; never select an input device."""
import json
import subprocess


class AudioSourceUnavailable(ValueError):
    pass


def parse_nodes(objects):
    nodes = []
    for obj in objects:
        props = obj.get('info', {}).get('props', {})
        media_class = props.get('media.class')
        if obj.get('type') != 'PipeWire:Interface:Node':
            continue
        if media_class != 'Stream/Output/Audio':
            continue
        try:
            serial = int(props.get('object.serial', 0))
        except (ValueError, TypeError):
            continue
        if serial <= 0:
            continue
        node = {'object_id': obj['id'], 'serial': serial, 'app': props.get('application.name'),
                'node': props.get('node.name'), 'process_id': props.get('application.process.id')}
        nodes.append(node)
    return nodes


def audio_nodes():
    result = subprocess.run(['pw-dump'], capture_output=True, text=True, check=True, timeout=2)
    return parse_nodes(json.loads(result.stdout))


def source_settings(profile):
    mode = profile.get('audio_source_mode', 'application')
    if mode != 'application':
        raise ValueError('当前仅支持指定程序播放流；全局输出模式已移除，请重新选择 Moonlight')
    app = profile.get('playback_application_name', 'Moonlight')
    node = profile.get('audio_node_name', '')
    for label, value in (('playback_application_name', app), ('audio_node_name', node)):
        if not isinstance(value, str) or len(value) > 512 or any(ord(c) < 32 for c in value):
            raise ValueError(label + ' must be a plain text name')
    serial = profile.get('audio_target_serial', 0)
    if isinstance(serial, bool) or not isinstance(serial, int) or serial < 0:
        raise ValueError('audio_target_serial must be a nonnegative integer')
    if mode == 'application' and not app.strip():
        raise ValueError('Select an audio application')
    return mode, app, node, serial


def resolve_source(profile, nodes):
    """Select the single playback stream of the configured application.

    Matching is by application name only; audio_target_serial is not used for
    selection because PipeWire serials change when the stream restarts.
    Zero or multiple matches fail closed.
    """
    mode, app, node, serial = source_settings(profile)
    matches = [n for n in nodes if n.get('media_class', 'Stream/Output/Audio') == 'Stream/Output/Audio'
               and n.get('app') == app]
    if len(matches) != 1:
        label = 'Moonlight playback stream' if mode == 'application' and app == 'Moonlight' else 'selected audio source'
        raise AudioSourceUnavailable('Expected exactly one ' + label +
                                     '; source absent or ambiguous')
    return matches[0]


def validation_nodes(profile):
    """Synthetic target for config validation, without querying the desktop."""
    mode, app, node, serial = source_settings(profile)
    return [{'app': app, 'serial': serial or 1, 'node': node,
             'media_class': 'Stream/Output/Audio'}]
