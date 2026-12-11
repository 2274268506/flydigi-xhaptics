# SPDX-License-Identifier: GPL-3.0-or-later
import sys
import tempfile
import unittest
import shutil
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from sync_select_touchpad import PATCHES, patched_source, sync


class MappingPatch(unittest.TestCase):
    def test_protocol_touchpad_flag_and_legacy_patch_upgrade(self):
        root = Path(__file__).resolve().parents[1]
        protocol = (root / 'build/moonlight-vrr-source/moonlight-common-c/moonlight-common-c/src/Limelight.h').read_text()
        self.assertIn('#define TOUCHPAD_FLAG 0x100000', protocol)
        self.assertIn('#define MISC_FLAG     0x200000', protocol)
        updated = patched_source('\n'.join(old for old, new in PATCHES))
        legacy = updated.replace('BACK_FLAG, TOUCHPAD_FLAG, pcmTouchpad', 'BACK_FLAG, MISC_FLAG, pcmTouchpad').replace('| TOUCHPAD_FLAG;', '| MISC_FLAG;')
        self.assertEqual(patched_source(legacy), updated)
        self.assertIn('selectToTouchpad(state->buttons, BACK_FLAG, TOUCHPAD_FLAG, pcmTouchpad)', updated)
        self.assertIn('supportedButtonFlags = (supportedButtonFlags & ~BACK_FLAG) | TOUCHPAD_FLAG;', updated)

    @unittest.skipUnless(shutil.which('g++'), 'C++ compiler unavailable')
    def test_compiled_mapping_press_release_and_other_buttons(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'mapping.cpp'
            source.write_text('''#include "SelectTouchpad.h"
#include <cassert>
int main() {
    const unsigned back=0x20, pad=0x100000, other=0x1000;
    assert(selectToTouchpad(back,back,pad,true)==pad);
    assert(selectToTouchpad(0,back,pad,true)==0);
    assert(selectToTouchpad(back|other,back,pad,true)==(pad|other));
    assert(selectToTouchpad(back|other,back,pad,false)==(back|other));
    assert(selectToTouchpad(pad,back,pad,true)==pad);
}
''')
            subprocess.run(['g++', '-std=c++11', '-I', str(Path(__file__).resolve().parents[1] / 'src'),
                            str(source), '-o', str(root / 'mapping')], check=True, capture_output=True)
            subprocess.run([str(root / 'mapping')], check=True)

    def test_patch_is_idempotent_and_preserves_unrelated_code(self):
        source = '\n'.join(old for old, new in PATCHES) + '\n// keep shortcut handling\n'
        updated = patched_source(source)
        self.assertEqual(patched_source(updated), updated)
        self.assertTrue(updated.endswith('// keep shortcut handling\n'))

    def test_unknown_source_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'app/streaming/input/gamepad.cpp'
            target.parent.mkdir(parents=True)
            target.write_text('unknown version')
            with self.assertRaises(ValueError):
                sync(root, apply=True)
            self.assertEqual(target.read_text(), 'unknown version')
            self.assertFalse(target.with_name('SelectTouchpad.h').exists())

    def test_dry_run_then_sync_installs_header(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'app/streaming/input/gamepad.cpp'
            target.parent.mkdir(parents=True)
            source = '\n'.join(old for old, new in PATCHES)
            target.write_text(source)
            self.assertTrue(sync(root)['needs_update'])
            self.assertEqual(target.read_text(), source)
            self.assertTrue(sync(root, apply=True)['applied'])
            self.assertTrue(target.with_name('SelectTouchpad.h').exists())
            self.assertFalse(sync(root)['needs_update'])
