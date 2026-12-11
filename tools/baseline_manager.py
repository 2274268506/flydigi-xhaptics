# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit read-only device comparison and confirmed local baseline adoption.

Never captures audio or sends motor/configuration commands. A short cooperative
lease excludes participating output owners; ReadOnly enforces command admission.
No baseline is accepted automatically. Revalidation precedes local profile edit.
"""
import copy
import hashlib
import json
import secrets
import time
from pathlib import Path

from controller_selection import open_verified_controller, identity_matches
from readonly_snapshot import ReadOnly
from flydigi import gpa6
from output_owner import output_lease
from session_record import atomic_json, identifier


class BaselineConflict(ValueError):
    pass


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def validate_snapshot(snapshot):
    if not isinstance(snapshot, dict) or snapshot.get('consistent') is not True or snapshot.get('error'):
        raise ValueError('基线快照不完整或不一致')
    if not isinstance(snapshot.get('uid_before'), str) or not snapshot['uid_before']:
        raise ValueError('基线缺少设备 UUID')
    if snapshot.get('uid_after') != snapshot['uid_before']:
        raise ValueError('快照 UUID 前后不一致')
    state = snapshot.get('status_before')
    if not isinstance(state, (list, tuple)) or len(state) != 6 or any(type(v) is not int for v in state):
        raise ValueError('基线配置状态无效')
    if list(snapshot.get('status_after', [])) != list(state) or not 0 <= state[0] <= 3:
        raise ValueError('基线配置状态前后不一致')
    info = snapshot.get('info', {})
    if (info.get('device_type') != 153 or info.get('features_raw') != 159
            or not isinstance(info.get('firmware'), (list, tuple)) or len(info['firmware']) != 7
            or info['firmware'][0] != 0x9086 or info.get('connection_mode') not in (0, 1)):
        raise ValueError('仅允许已验证的 SKU153 / 0x9f / 0x9086 有线或接收器设备')
    ram = snapshot.get('ram', {})
    if set(ram) != {'1', '4', '5', '6'}:
        raise ValueError('基线 RAM 块不完整')
    for key, record in ram.items():
        data = bytes.fromhex(record['hex'])
        if not data or len(data) != record.get('bytes') or digest(data) != record.get('sha256'):
            raise ValueError('基线 RAM ' + key + ' 长度或哈希错误')
    if len(bytes.fromhex(ram['6']['hex'])) != 64:
        raise ValueError('马达 RAM6 长度无效')
    return snapshot


def fingerprint(snapshot):
    info = snapshot['info']
    return {'uuid': snapshot['uid_before'],
            'info': {key: list(info[key]) if key == 'firmware' else info[key]
                     for key in ('device_type', 'features_raw', 'firmware', 'connection_mode')},
            'state': list(snapshot['status_before']),
            'ram': {key: value['sha256'] for key, value in snapshot['ram'].items()}}


def compare_snapshots(old, new):
    validate_snapshot(old); validate_snapshot(new)
    fields = [('uuid', old['uid_before'], new['uid_before'])]
    for key in ('device_type', 'features_raw', 'firmware', 'connection_mode'):
        a, b = old['info'][key], new['info'][key]
        fields.append((key, list(a) if key == 'firmware' else a, list(b) if key == 'firmware' else b))
    identity = [{'field': key, 'before': a, 'after': b, 'matches': a == b} for key, a, b in fields]
    ram = []
    for key in ('1', '4', '5', '6'):
        a, b = [bytes.fromhex(s['ram'][key]['hex']) for s in (old, new)]
        offsets = [i for i in range(max(len(a), len(b))) if a[i:i+1] != b[i:i+1]]
        ram.append({'id': key, 'matches': a == b, 'before_sha256': digest(a), 'after_sha256': digest(b),
                    'before_bytes': len(a), 'after_bytes': len(b), 'changed_bytes': len(offsets),
                    'changed_offsets': offsets[:32], 'offsets_truncated': len(offsets) > 32})
    state = [{'index': i, 'before': a, 'after': b, 'matches': a == b}
             for i, (a, b) in enumerate(zip(old['status_before'], new['status_before']))]
    # A slot switch or identity/connection change needs a separately reviewed
    # baseline, never an in-place confirmation under a different identity.
    adoptable = all(item['matches'] for item in identity) and state[0]['matches']
    return {'identity': identity, 'configuration': state, 'ram': ram,
            'matches': all(item['matches'] for item in identity + state + ram),
            'adoptable_identity': adoptable,
            'battery': {'before': old['info'].get('battery_level'), 'after': new['info'].get('battery_level'),
                        'affects_identity': False}}


def capture_current(baseline):
    """Two complete matching reads under one verified fd and controller claim."""
    validate_snapshot(baseline)
    with open_verified_controller(baseline) as ctrl:
        with ctrl.claim():
            audit = ReadOnly(ctrl)
            protocol = gpa6.Protocol(audit)
            snapshots = []
            for _ in range(2):
                info, uid = protocol.info(), protocol.uid()
                if not identity_matches(info, baseline['info']) or uid != baseline['uid_before']:
                    raise BaselineConflict('设备身份、固件或连接方式变化；不允许更新当前配置基线')
                before = list(protocol.config_state())
                ram = {}
                for key in ('1', '4', '5', '6'):
                    raw = protocol.read_ram(int(key))
                    ram[key] = {'hex': raw.hex(), 'bytes': len(raw), 'sha256': digest(raw)}
                after, uid_after = list(protocol.config_state()), protocol.uid()
                snapshot = {'classification': 'local-hardware-read-only', 'device': str(ctrl.path),
                            'info': info, 'uid_before': uid, 'uid_after': uid_after,
                            'status_before': before, 'status_after': after, 'ram': ram,
                            'consistent': before == after and uid == uid_after,
                            'motor_commands_sent': 0, 'configuration_write_commands_sent': 0}
                validate_snapshot(snapshot)
                snapshots.append(snapshot)
            if fingerprint(snapshots[0]) != fingerprint(snapshots[1]):
                raise BaselineConflict('两次只读结果不稳定；请等待设备稳定后重新检查')
            snapshot = snapshots[-1]
            snapshot['trace'] = audit.trace
            snapshot['matching_reads'] = 2
            return snapshot


class BaselineManager:
    def __init__(self, store, runtime, capture=capture_current, lease_path=None):
        self.store, self.runtime, self.capture = store, runtime, capture
        self.lease_path = lease_path
        self.previews = {}

    def _idle(self):
        state = self.runtime.status()
        if state.get('active') or state.get('closing'):
            raise BaselineConflict('请先停止输出并等待清理完成，再进行设备检查或更新基线')

    def _selected(self, request):
        if not isinstance(request, dict):
            raise ValueError('请求必须是对象')
        profile_id = request.get('id')
        profile, revision = self.store.load(profile_id)
        if not secrets.compare_digest(str(request.get('expected_revision', '')), revision):
            raise BaselineConflict('配置已变化；请重新载入后检查')
        value = profile.get('baseline')
        if not isinstance(value, str):
            raise ValueError('配置缺少基线路径')
        path = Path(value)
        path = path if path.is_absolute() else self.store.root / path
        evidence = (self.store.root / 'evidence').resolve()
        if path.is_symlink() or not path.resolve().is_relative_to(evidence):
            raise ValueError('只允许 evidence 内的普通基线快照')
        raw = path.read_bytes()
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError('基线文件过大')
        return profile_id, profile, revision, path, digest(raw), validate_snapshot(json.loads(raw))

    def inspect(self, request):
        self._idle()
        with output_lease(True, role='baseline-readonly', path=self.lease_path):
            self._idle()
            profile_id, profile, revision, old_path, old_hash, old = self._selected(request)
            snapshot = validate_snapshot(self.capture(old))
            diff = compare_snapshots(old, snapshot)
            directory = self.store.root / 'evidence' / identifier('baseline-check')
            directory.mkdir(parents=True, exist_ok=False)
            path = directory / 'snapshot.json'
            atomic_json(path, snapshot)
            token = secrets.token_urlsafe(24)
            self.previews = {key: value for key, value in self.previews.items()
                             if time.monotonic() - value['created'] < 120}
            if len(self.previews) >= 8:
                self.previews.pop(next(iter(self.previews)))
            self.previews[token] = {'profile_id': profile_id, 'revision': revision, 'old_path': str(old_path.resolve()),
                'old_hash': old_hash, 'path': path, 'snapshot_hash': digest(path.read_bytes()),
                'fingerprint': fingerprint(snapshot), 'created': time.monotonic()}
            writable = profile_id.startswith('user/')
            result = {'id': profile_id, 'revision': revision, 'preview_id': token, 'diff': diff,
                      'snapshot': str(path.relative_to(self.store.root)), 'expires_seconds': 120,
                      'can_update': writable and diff['adoptable_identity'] and not diff['matches'],
                      'scope': '只读设备查询；未录音、未发送马达或配置写命令',
                      'message': '状态与基线一致，无需更新' if diff['matches'] else
                          '只读差异已记录。确认这些变化符合预期后才可更新；更新前会再次读取验证。' if writable
                          else '预置配置只读，请先另存为自定义配置，再检查更新。'}
            atomic_json(directory / 'comparison.json', result)
            return result

    def adopt(self, request):
        self._idle()
        if not isinstance(request, dict) or request.get('confirm') is not True:
            raise ValueError('必须明确确认已查看差异且设备配置变化符合预期')
        preview = self.previews.get(request.get('preview_id', ''))
        if not preview or time.monotonic() - preview['created'] >= 120:
            raise BaselineConflict('检查结果已过期或不属于本服务；请重新检查')
        if request.get('id') != preview['profile_id'] or request.get('expected_revision') != preview['revision']:
            raise BaselineConflict('检查与当前配置不一致；请重新检查')
        if not preview['profile_id'].startswith('user/'):
            raise ValueError('预置配置不能直接更新，请另存为自定义配置')
        with output_lease(True, role='baseline-confirm', path=self.lease_path):
            self._idle()
            profile_id, profile, revision, old_path, old_hash, old = self._selected(request)
            if old_hash != preview['old_hash'] or str(old_path.resolve()) != preview['old_path']:
                raise BaselineConflict('原基线已变化；请重新检查')
            path = preview['path']
            if path.is_symlink() or digest(path.read_bytes()) != preview['snapshot_hash']:
                raise BaselineConflict('检查快照已变化；请重新检查')
            snapshot = validate_snapshot(json.loads(path.read_bytes()))
            diff = compare_snapshots(old, snapshot)
            if not diff['adoptable_identity'] or diff['matches']:
                raise BaselineConflict('设备身份/槽位不一致或无需更新；拒绝采用')
            current = validate_snapshot(self.capture(old))
            if fingerprint(current) != preview['fingerprint']:
                raise BaselineConflict('设备状态在确认前再次变化；请重新检查，未修改配置')
            # Recheck files after device reads; this is a local CAS check, not
            # a transaction against unrelated editors that ignore revisions.
            _, _, latest, _, latest_hash, _ = self._selected(request)
            if latest != revision or latest_hash != old_hash:
                raise BaselineConflict('配置或原基线已变化；未更新')
            if path.is_symlink() or digest(path.read_bytes()) != preview['snapshot_hash']:
                raise BaselineConflict('检查快照在确认期间变化；未更新')
            old_profile = self.store.path(profile_id).read_bytes()
            if digest(old_profile) != revision:
                raise BaselineConflict('配置在确认期间变化；未更新')
            directory = path.parent
            backup = directory / 'profile-before.json'
            backup.write_bytes(old_profile)
            updated = copy.deepcopy(profile)
            updated['baseline'] = str(path.relative_to(self.store.root))
            audit = {'classification': 'confirmed local profile baseline update; no device writes',
                     'profile_id': profile_id, 'before_revision': revision,
                     'before_baseline': profile['baseline'], 'after_baseline': updated['baseline'],
                     'backup': str(backup.relative_to(self.store.root)), 'status': 'pending'}
            atomic_json(directory / 'adoption.json', audit)
            atomic_json(self.store.path(profile_id), updated)
            self.previews.pop(request['preview_id'], None)
            audit.update(status='completed', after_revision=self.store.load(profile_id)[1])
            atomic_json(directory / 'adoption.json', audit)
            return {'id': profile_id, 'profile': updated, 'revision': audit['after_revision'],
                    'message': '所选配置基线已更新；其他参数和旧快照保留，未启动输出',
                    **self.store.commands(profile_id)}
