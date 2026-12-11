# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic snapshots, mocked capture and private lease; no device access."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from baseline_manager import BaselineManager, BaselineConflict, compare_snapshots, digest, capture_current
from controller_selection import identity_comparison, identity_matches
from output_owner import output_lease, OutputBusy
from settings_ui import ProfileStore


def snapshot():
    ram = {}
    for key in ('1','4','5','6'):
        raw = bytes(64 if key == '6' else 24)
        ram[key] = {'hex':raw.hex(), 'bytes':len(raw), 'sha256':digest(raw)}
    state = [0,11,22,33,44,55]
    return {'consistent':True,'uid_before':'fixture-uuid','uid_after':'fixture-uuid',
        'info':{'device_type':153,'features_raw':159,'connection_mode':1,
                'firmware':[0x9086,1289,275,0,326,0,4195],'battery_level':8},
        'status_before':state,'status_after':list(state),'ram':ram}


def changed():
    data = snapshot()
    data['status_before'][1] = data['status_after'][1] = 99
    raw = b'\x01' + bytes(23)
    data['ram']['5'] = {'hex':raw.hex(),'bytes':len(raw),'sha256':digest(raw)}
    return data


class Baselines(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root/'profiles/user').mkdir(parents=True)
        (self.root/'evidence/old').mkdir(parents=True)
        self.old = self.root/'evidence/old/snapshot.json'
        self.old.write_text(json.dumps(snapshot()))
        self.file = self.root/'profiles/user/test.json'
        self.profile = {'name':'fixture','baseline':'evidence/old/snapshot.json','gain':.1785,
                        'voice_filter_profile':'balanced','unrelated':{'keep':True}}
        self.file.write_text(json.dumps(self.profile))
        self.store = ProfileStore(self.root)
        self.runtime = Mock()
        self.runtime.status.return_value = {'active':False,'closing':False}
        self.capture = Mock(side_effect=lambda _:copy.deepcopy(changed()))
        self.lease = self.root/'lease'
        self.manager = BaselineManager(self.store,self.runtime,self.capture,self.lease)
        self.request = {'id':'user/test.json','expected_revision':self.store.load('user/test.json')[1]}
        self.before = self.file.read_bytes()

    def tearDown(self):
        self.tmp.cleanup()

    def preview(self):
        return self.manager.inspect(self.request)

    def adoption(self, preview):
        return dict(self.request,preview_id=preview['preview_id'],confirm=True)

    def test_preview_is_read_only_and_diff_specific(self):
        preview = self.preview()
        self.assertTrue(preview['can_update'])
        self.assertFalse(preview['diff']['configuration'][1]['matches'])
        ram = next(r for r in preview['diff']['ram'] if r['id']=='5')
        self.assertEqual(ram['changed_offsets'],[0])
        self.assertEqual(self.file.read_bytes(),self.before)
        self.assertTrue((self.root/preview['snapshot']).is_file())

    def test_confirmed_update_only_changes_baseline_and_keeps_audit(self):
        preview = self.preview()
        result = self.manager.adopt(self.adoption(preview))
        actual,_ = self.store.load('user/test.json')
        expected = dict(self.profile,baseline=preview['snapshot'])
        self.assertEqual(actual,expected)
        self.assertNotEqual(result['revision'],self.request['expected_revision'])
        self.assertEqual(json.loads(self.old.read_text()),snapshot())
        directory = (self.root/preview['snapshot']).parent
        self.assertEqual((directory/'profile-before.json').read_bytes(),self.before)
        self.assertEqual(json.loads((directory/'adoption.json').read_text())['status'],'completed')
        self.assertEqual(self.capture.call_count,2)
        with self.assertRaises(BaselineConflict):self.manager.adopt(self.adoption(preview))

    def test_no_confirmation_no_update(self):
        preview=self.preview()
        request=self.adoption(preview);request['confirm']=False
        with self.assertRaises(ValueError):self.manager.adopt(request)
        self.assertEqual(self.capture.call_count,1)
        self.assertEqual(self.file.read_bytes(),self.before)

    def test_changed_device_during_confirmation_refused(self):
        preview=self.preview()
        new=changed();new['status_before'][2]=new['status_after'][2]=100
        self.capture.side_effect=lambda _:new
        with self.assertRaisesRegex(BaselineConflict,'再次变化'):
            self.manager.adopt(self.adoption(preview))
        self.assertEqual(self.file.read_bytes(),self.before)

    def test_expired_preview_and_wrong_profile_refused(self):
        preview=self.preview()
        self.manager.previews[preview['preview_id']]['created']-=121
        with self.assertRaises(BaselineConflict):self.manager.adopt(self.adoption(preview))
        with self.assertRaises(ValueError):self.manager.inspect({'id':'../../bad','expected_revision':'x'})

    def test_modified_profile_snapshot_or_baseline_refused(self):
        for target in ('profile','snapshot','baseline'):
            with self.subTest(target=target):
                self.file.write_bytes(self.before)
                self.old.write_text(json.dumps(snapshot()))
                self.request['expected_revision']=self.store.load('user/test.json')[1]
                preview=self.preview()
                path={'profile':self.file,'snapshot':self.root/preview['snapshot'],'baseline':self.old}[target]
                path.write_bytes(path.read_bytes()+b' ')
                with self.assertRaises(BaselineConflict):self.manager.adopt(self.adoption(preview))

    def test_active_or_foreign_output_prevents_capture(self):
        self.runtime.status.return_value={'active':True}
        with self.assertRaises(BaselineConflict):self.preview()
        self.capture.assert_not_called()
        self.runtime.status.return_value={'active':False}
        with output_lease(True,path=self.lease):
            with self.assertRaises(OutputBusy):self.preview()
        self.capture.assert_not_called()

    def test_identity_connection_firmware_or_slot_change_not_adoptable(self):
        for kind in ('uuid','firmware','connection','slot'):
            data=changed()
            if kind=='uuid':data['uid_before']=data['uid_after']='different'
            if kind=='firmware':data['info']['firmware'][1]+=1
            if kind=='connection':data['info']['connection_mode']=0
            if kind=='slot':data['status_before'][0]=data['status_after'][0]=1
            self.capture.side_effect=lambda _,s=data:copy.deepcopy(s)
            preview=self.preview()
            self.assertFalse(preview['can_update'])
            with self.assertRaises(BaselineConflict):self.manager.adopt(self.adoption(preview))

    def test_battery_only_change_does_not_require_update(self):
        data=snapshot();data['info']['battery_level']=3
        diff=compare_snapshots(snapshot(),data)
        self.assertTrue(diff['matches'])
        self.assertFalse(diff['battery']['affects_identity'])

    def test_builtin_readonly_and_bad_snapshot_rejected(self):
        (self.root/'profiles/base.json').write_bytes(self.before)
        request={'id':'base.json','expected_revision':self.store.load('base.json')[1]}
        preview=self.manager.inspect(request)
        self.assertFalse(preview['can_update'])
        with self.assertRaises(ValueError):self.manager.adopt(dict(request,preview_id=preview['preview_id'],confirm=True))
        self.capture.side_effect=lambda _:{'consistent':False}
        with self.assertRaises(ValueError):self.preview()

    def test_snapshot_symlink_refused(self):
        preview=self.preview()
        path=self.root/preview['snapshot'];path.unlink();path.symlink_to(self.old)
        with self.assertRaises(BaselineConflict):self.manager.adopt(self.adoption(preview))

    def test_capture_uses_read_only_two_complete_matching_reads(self):
        old=snapshot(); controller=Mock(path='/fixture/hidraw')
        controller.claim.return_value=nullcontext()
        protocol=Mock()
        protocol.info.return_value=dict(old['info'],firmware=tuple(old['info']['firmware']))
        protocol.uid.return_value=old['uid_before']
        protocol.config_state.return_value=old['status_before']
        protocol.read_ram.side_effect=lambda key:bytes.fromhex(old['ram'][str(key)]['hex'])
        with patch('baseline_manager.open_verified_controller',return_value=nullcontext(controller)), \
             patch('baseline_manager.gpa6.Protocol',return_value=protocol) as codec:
            result=capture_current(old)
        self.assertEqual(result['matching_reads'],2)
        self.assertEqual(protocol.read_ram.call_count,8)
        self.assertEqual(result['motor_commands_sent'],0)
        self.assertEqual(codec.call_args.args[0].__class__.__name__,'ReadOnly')

    def test_firmware_tuple_and_json_list_compare_by_values(self):
        before=snapshot();current=copy.deepcopy(before)
        current['info']['firmware']=tuple(current['info']['firmware'])
        self.assertTrue(identity_matches(current['info'],before['info']))
        self.assertTrue(identity_comparison(current['info'],before['info'])['firmware']['matches'])
        self.assertTrue(compare_snapshots(before,current)['matches'])
        self.capture.side_effect=lambda _:copy.deepcopy(current)
        preview=self.preview()
        self.assertTrue(preview['diff']['matches'])
        self.assertFalse(preview['can_update'])
        current['info']['firmware']=tuple([0x9086,999,275,0,326,0,4195])
        self.assertFalse(identity_comparison(current['info'],before['info'])['firmware']['matches'])

    def test_confirmation_capture_error_preserves_profile(self):
        preview=self.preview()
        self.capture.side_effect=OSError('fixture device gone')
        with self.assertRaises(OSError):self.manager.adopt(self.adoption(preview))
        self.assertEqual(self.file.read_bytes(),self.before)


if __name__=='__main__':unittest.main()
