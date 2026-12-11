#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Install src/MoonlightFeedbackExport.h into the client build tree.

The qmake/make build does not track this header as a dependency, so after a
header edit the objects that include it must be made stale explicitly. This tool
copies the header and touches every source that includes it. Default is a dry
run that only reports; --apply performs the copy and touch. It never runs make.
"""
import argparse
import hashlib
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADER_NAME = 'MoonlightFeedbackExport.h'


def includers(source_root):
    found = []
    for path in sorted((source_root / 'app').rglob('*')):
        if path.suffix in ('.cpp', '.h', '.hpp') and path.is_file():
            try:
                if HEADER_NAME in path.read_text(encoding='utf-8', errors='replace'):
                    found.append(path)
            except OSError:
                continue
    return found


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def plan(src_header, source_root):
    installed = source_root / 'app/streaming/input' / HEADER_NAME
    return {
        'source_sha256': sha(src_header),
        'installed': str(installed),
        'installed_sha256': sha(installed) if installed.exists() else None,
        'needs_copy': not installed.exists() or sha(installed) != sha(src_header),
        'includers': [str(p.relative_to(source_root)) for p in includers(source_root)],
    }


def apply(src_header, source_root):
    report = plan(src_header, source_root)
    if report['needs_copy']:
        Path(report['installed']).write_bytes(src_header.read_bytes())
    for rel in report['includers']:
        os.utime(source_root / rel, None)
    report['applied'] = True
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='Sync the exporter header into the client build tree.')
    parser.add_argument('--src', type=Path, default=ROOT / 'src' / HEADER_NAME)
    parser.add_argument('--source-root', type=Path, default=ROOT / 'build/moonlight-vrr-source')
    parser.add_argument('--apply', action='store_true', help='copy and touch; default is a dry run')
    args = parser.parse_args(argv)
    if args.apply:
        report = apply(args.src, args.source_root)
    else:
        report = plan(args.src, args.source_root)
        report['applied'] = False
    print(report)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
