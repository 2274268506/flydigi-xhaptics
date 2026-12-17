import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import moonlight_release as m

class Release(unittest.TestCase):
    def test_install_and_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / m.BINARY; target.parent.mkdir(parents=True)
            target.write_bytes(b'\x7fELF' + b''.join(m.MARKERS) + b'old')
            manifest = root / m.MANIFEST; manifest.parent.mkdir(parents=True)
            old = {'binary_sha256':m.digest(target)}
            manifest.write_text(json.dumps(old))
            new = root / 'new'; new.write_bytes(target.read_bytes() + b'new')
            record = {'binary_sha256':m.digest(new)}
            with patch.object(m, 'ensure_stopped'):
                backup = m.switch(root, new, record)
                self.assertEqual(m.digest(target), record['binary_sha256'])
                m.switch(root, backup / 'moonlight', json.loads((backup / 'build.json').read_text()))
            self.assertEqual(m.digest(target), old['binary_sha256'])

    def test_invalid_build_never_changes_installed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); bad = root / 'bad'; bad.write_bytes(b'bad')
            with self.assertRaises(ValueError): m.switch(root, bad, {'binary_sha256':m.digest(bad)})
            self.assertFalse((root / m.BINARY).exists())

    def test_running_client_refuses_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); target=root/m.BINARY;target.parent.mkdir(parents=True)
            target.write_bytes(b'\x7fELF'+b''.join(m.MARKERS))
            manifest=root/m.MANIFEST;manifest.parent.mkdir(parents=True)
            record={'binary_sha256':m.digest(target)};manifest.write_text(json.dumps(record))
            with patch.object(m,'ensure_stopped',side_effect=RuntimeError('running')):
                with self.assertRaises(RuntimeError):m.switch(root,target,record)
            self.assertEqual(m.digest(target),record['binary_sha256'])

    def test_manifest_replace_failure_restores_previous_pair(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);target=root/m.BINARY;target.parent.mkdir(parents=True)
            original=b'\x7fELF'+b''.join(m.MARKERS)+b'old';target.write_bytes(original)
            manifest=root/m.MANIFEST;manifest.parent.mkdir(parents=True)
            old={'binary_sha256':m.digest(target)};manifest.write_text(json.dumps(old))
            new=root/'new';new.write_bytes(original+b'new')
            replace=m.replace_file
            def fail_once(source,destination):
                if source.name=='incoming.json':raise OSError('fixture manifest failure')
                replace(source,destination)
            with patch.object(m,'ensure_stopped'), patch.object(m,'replace_file',side_effect=fail_once):
                with self.assertRaises(OSError):m.switch(root,new,{'binary_sha256':m.digest(new)})
            self.assertEqual(target.read_bytes(),original)
            self.assertEqual(json.loads(manifest.read_text()),old)

    def test_recovery_restores_from_valid_backup_despite_broken_install(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);target=root/m.BINARY;target.parent.mkdir(parents=True)
            target.write_bytes(b'interrupted install')
            manifest=root/m.MANIFEST;manifest.parent.mkdir(parents=True)
            manifest.write_text('{broken json')
            saved=root/'saved';saved.mkdir()
            binary=saved/'moonlight';binary.write_bytes(b'\x7fELF'+b''.join(m.MARKERS))
            record={'binary_sha256':m.digest(binary)}
            with patch.object(m,'ensure_stopped'):
                m.switch(root,binary,record,recovery=True)
            m.validate(target,json.loads(manifest.read_text()))

    def test_source_change_after_validation_never_installs(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);target=root/m.BINARY;target.parent.mkdir(parents=True)
            original=b'\x7fELF'+b''.join(m.MARKERS);target.write_bytes(original)
            manifest=root/m.MANIFEST;manifest.parent.mkdir(parents=True)
            record={'binary_sha256':m.digest(target)};manifest.write_text(json.dumps(record))
            source=root/'source';source.write_bytes(original)
            with patch.object(m,'ensure_stopped',side_effect=lambda _:source.write_bytes(b'changed')):
                with self.assertRaises(ValueError):m.switch(root,source,record)
            self.assertEqual(target.read_bytes(),original)
