#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Install or restore a local Moonlight build and its matching attestation."""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BINARY = Path('build/moonlight-vrr-compile/app/moonlight')
MANIFEST = Path('evidence/moonlight-pcm-continuous-composite-20261210/build.json')
MARKERS = (b'XHAPTICS_FEEDBACK_PCM_OBSERVE', b'XHAPTICS_FEEDBACK_PCM_CONTINUOUS', b'XHAPTICS_FEEDBACK_SOCKET', b'exportRawPcm')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(binary, record):
    blob = binary.read_bytes()
    if not blob.startswith(b'\x7fELF') or not all(marker in blob for marker in MARKERS):
        raise ValueError('Not a compatible PCM Moonlight ELF build')
    if record.get('binary_sha256') != hashlib.sha256(blob).hexdigest():
        raise ValueError('Binary and build record hash mismatch')


def ensure_stopped(binary):
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            path = os.readlink(proc / 'exe').removesuffix(' (deleted)')
            if Path(path) == binary:
                raise RuntimeError('Exit Moonlight before switching versions')
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            pass


def replace_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.release-', dir=target.parent)
    os.close(fd)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def switch(root, binary, record, *, recovery=False):
    target, manifest = root / BINARY, root / MANIFEST
    validate(binary, record)
    if not recovery:
        validate(target, json.loads(manifest.read_text()))
    ensure_stopped(target)
    backups = root / 'build/moonlight-releases'
    backups.mkdir(parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix=datetime.datetime.now().strftime('%Y%m%dT%H%M%S-'), dir=backups))
    # Preserve even an interrupted installation for diagnosis.
    for source, name in ((target, 'moonlight'), (manifest, 'build.json')):
        if source.exists():
            shutil.copy2(source, backup / name)
    staged = backup / 'incoming.json'
    record = dict(record, binary=str(BINARY))
    staged.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
    incoming = backup / 'incoming-moonlight'
    shutil.copy2(binary, incoming)
    validate(incoming, record)
    try:
        replace_file(incoming, target)
        replace_file(staged, manifest)
        validate(target, json.loads(manifest.read_text()))
    except Exception:
        for saved, destination in ((backup / 'moonlight', target), (backup / 'build.json', manifest)):
            if saved.exists():
                replace_file(saved, destination)
            else:
                destination.unlink(missing_ok=True)
        raise
    finally:
        staged.unlink(missing_ok=True)
        incoming.unlink(missing_ok=True)
    return backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    install = actions.add_parser('install')
    install.add_argument('--binary', type=Path, required=True)
    install.add_argument('--manifest', type=Path, required=True)
    rollback = actions.add_parser('rollback')
    rollback.add_argument('backup', type=Path)
    actions.add_parser('status')
    args = parser.parse_args()
    lock = ROOT / 'build/moonlight-release.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        with lock.open('a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.action == 'status':
                record = json.loads((ROOT / MANIFEST).read_text())
                validate(ROOT / BINARY, record)
                print(json.dumps({'binary': str(ROOT / BINARY), 'sha256': record['binary_sha256'],
                                  'source_commit': record.get('source_commit'),
                                  'backups': [str(p) for p in sorted((ROOT / 'build/moonlight-releases').glob('*'))]}, indent=2))
                return
            binary = args.binary if args.action == 'install' else args.backup / 'moonlight'
            manifest = args.manifest if args.action == 'install' else args.backup / 'build.json'
            backup = switch(ROOT, binary.resolve(), json.loads(manifest.read_text()), recovery=args.action == 'rollback')
            print('Version switched. Previous version: ' + str(backup))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
