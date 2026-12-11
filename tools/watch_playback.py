#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Metadata-only subprocess; keeps pw-dump JSON parsing off the motor GIL."""
import json
import subprocess
import sys
import time
from audio_sources import parse_nodes


def check_target(target, dump):
    """Raise if the selected playback node is absent or its identity changed."""
    nodes = parse_nodes(dump)
    found = [node for node in nodes if node['serial'] == target['serial']]
    if found != [target]:
        raise ValueError('Selected playback disappeared or changed identity')


def main():
    target = json.loads(sys.argv[1])
    while True:
        time.sleep(0.25)
        try:
            result = subprocess.run(['pw-dump'], capture_output=True, text=True, check=True, timeout=2)
            check_target(target, json.loads(result.stdout))
        except Exception as exc:
            print(str(exc), flush=True)
            return 1


if __name__ == '__main__':
    raise SystemExit(main())
