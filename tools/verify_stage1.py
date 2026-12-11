#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Recheck supplied artifacts without modifying originals or running vendor code."""
import argparse
import hashlib
import json
from pathlib import Path


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def verify(stage, installer=None):
    inventory = json.loads((stage / 'inventory.json').read_text())
    failures = []
    app = stage / 'extracted/{app}'
    for entry in inventory:
        p = app / entry['path']
        try:
            if not p.resolve().is_relative_to(app.resolve()):
                raise ValueError('inventory path escapes application directory')
            if p.stat().st_size != entry['bytes'] or digest(p) != entry['sha256']:
                failures.append(entry['path'])
        except (OSError, ValueError) as exc:
            failures.append({'path': entry['path'], 'error': str(exc)})
    snapshots = {}
    configs = {}
    for f in sorted((stage / 'runtime').glob('global-*.json')):
        d = json.loads(f.read_text())
        configs[f.name] = d['config']
        snapshots[f.name] = {'revision': d.get('revision'), 'enabled': d['config'].get('enabled'),
                             'grip_mix': d['config'].get('grip', {}).get('mix')}
    observations = json.loads((stage / 'mode-observations.json').read_text())
    expected_modes = {'global-baseline.json': (True, True),
                      'global-grip-clean.json': (True, False),
                      'global-grip-audio.json': (False, True),
                      'global-grip-off.json': (False, False),
                      'global-restored.json': (True, True)}
    mode_checks = {}
    for name, expected in expected_modes.items():
        mix = configs[name]['grip']['mix']
        mode_checks[name] = (mix['fusion']['enabled'], mix['grip']['enabled']) == expected
    result = {'classification': 'local-file-reverification; not motor testing',
              'inventory_total': len(inventory), 'inventory_failures': failures,
              'snapshots': snapshots,
              'grip_enabled_mapping_checks': mode_checks,
              'trigger_mix_unchanged_across_snapshots': all(
                  cfg['trigger']['mix'] == configs['global-baseline.json']['trigger']['mix'] for cfg in configs.values()),
              'restored_config_equals_baseline': configs['global-baseline.json'] == configs['global-restored.json'],
              'mode_observation_global_enabled': [{'name': x.get('name'), 'enabled': x.get('globalEnabled')} for x in observations],
              'baseline_enabled_false_claim_conflicts_with_snapshot': configs['global-baseline.json'].get('enabled') is not False,
              'evidence_limit': 'Snapshots show persisted state; they do not prove physical motor output, UI timing, or who changed the global switch.'}
    if installer:
        sha = digest(installer)
        result['installer'] = {'bytes': installer.stat().st_size, 'sha256': sha,
            'matches_supplied': installer.stat().st_size == 61250144 and sha == '097a867c9192c7b3104cd07ef6c2e0fdde31a2c7884a76dcdf885f200a89b0b8'}
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', type=Path)
    parser.add_argument('--installer', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = verify(args.stage, args.installer)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(args.output)
    raise SystemExit(bool(result['inventory_failures']) or not result.get('installer', {}).get('matches_supplied', True)
                     or not result['restored_config_equals_baseline']
                     or not all(result['grip_enabled_mapping_checks'].values()))
