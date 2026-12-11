# SPDX-License-Identifier: GPL-3.0-or-later
"""Prepare auditable VRR observation guards without editing an upstream tree.

Reads exact committed files and refuses unrelated working changes. Emits a
complete clean-tree patch plus an incremental patch for the already reviewed
legacy export checkout. No checkout reset, rebase, source edit or client launch.
"""
import argparse
import difflib
import hashlib
import json
from pathlib import Path
import re
import subprocess

from prepare_moonlight_feedback import ROOT, SOURCE_PATH, HEADER_NAME, body_end, code_only, patch_source

DUALSENSE = 'app/streaming/input/dualsensehaptics.cpp'
STEAM = 'app/streaming/input/steamcontroller/steamcontrollerhost.cpp'
INPUT = 'app/streaming/input/input.cpp'


def insert_guard(text, qualified_name, parameters, guard, required):
    masked = code_only(text)
    pattern = r'\b(?:void|bool)\s+' + re.escape(qualified_name) + r'\s*\(([^()]*)\)\s*\{'
    matches = list(re.finditer(pattern, masked))
    matches = [match for match in matches if re.sub(r'\s+', '', match.group(1)) == re.sub(r'\s+', '', parameters)]
    if len(matches) != 1:
        raise ValueError('Expected one named implementation/signature for ' + qualified_name)
    match = matches[0]
    if re.sub(r'\s+', '', match.group(1)) != re.sub(r'\s+', '', parameters):
        raise ValueError('Upstream signature changed: ' + qualified_name)
    function = masked[match.end():body_end(masked, match.end())]
    if not all(re.search(value, function) for value in required):
        raise ValueError('Upstream output/ownership changed: ' + qualified_name)
    return text[:match.end()] + guard + text[match.end():]


def guard_gamepad(text, pcm=False):
    anchor = '        hapticCaps = 0;\n'
    end = '        mapping = SDL_GameControllerMapping(state->controller);'
    starts = list(re.finditer(r'^        hapticCaps = 0;\n', text, re.M))
    if len(starts) != 1 or text.count(end) != 1:
        raise ValueError('Upstream capability-probe layout changed')
    start = starts[0].end()
    finish = text.index(end, start)
    block = text[start:finish]
    if ('SDL_GameControllerRumble(controller, 1, 1, 1)' not in block or
            'SDL_GameControllerHasRumble(controller)' not in block):
        raise ValueError('Unrecognized capability probing; review before suppressing')
    replacement = ('        if (xhaptics_feedback::suppresses(state->index)) {\n'
        '            // Export callbacks without any physical capability probe.\n'
        '            hapticCaps |= ML_HAPTIC_GC_RUMBLE | ML_HAPTIC_GC_TRIGGER_RUMBLE;\n'
        '        } else {\n' + block + '        }\n\n')
    result = text[:start] + replacement + text[finish:]
    if pcm:
        capability = '    if (state->hapticsAttached) capabilities |= LI_CCAP_HAPTICS_PCM;'
        removal = '            if (state->hapticsAttached) DualSenseHaptics::detach(state->index);'
        for anchor in (capability, removal):
            if result.count(anchor) != 1:
                raise ValueError('PCM capability/slot lifetime layout changed; review upstream')
        result = result.replace(capability,
            '    // Explicit statistics receiver, never a physical renderer.\n'
            '    if (state->hapticsAttached || xhaptics_feedback::registerPcmSlot(state->index, state->jsId))\n'
            '        capabilities |= LI_CCAP_HAPTICS_PCM;')
        result = result.replace(removal,
            '            xhaptics_feedback::unregisterPcmSlot(state->index, state->jsId);\n' + removal)
    return result


def guard_dualsense(text, pcm=False):
    if HEADER_NAME in text:
        raise ValueError('DualSense source already guarded')
    text = insert_guard(text, 'DualSenseHaptics::attach',
        'unsigned slot, SDL_GameController* controller',
        '\n    if (xhaptics_feedback::suppresses(slot)) return false;',
        [r'openDualSenseBluetoothOutput\s*\(', r'openAlsaUsb\s*\('])
    text = insert_guard(text, 'DualSenseHaptics::receive',
        'uint16_t slot, uint32_t sequence, const uint8_t* pcm, uint16_t frames',
        ('\n    if (xhaptics_feedback::observePcm(slot, sequence, pcm, frames)) return;' if pcm else '') +
        '\n    if (xhaptics_feedback::intercept(slot, 0, 0, "pcm_blocked")) return;',
        [r'registry\s*\[\s*slot\s*\]\s*->\s*receive\s*\('])
    text = insert_guard(text, 'DualSenseHaptics::receiveSpeaker',
        'uint16_t slot, uint64_t owner, uint32_t generation, uint32_t sequence, '
        'uint64_t samplePosition, uint16_t flags, const uint8_t *pcm, uint16_t frames',
        '\n    if (xhaptics_feedback::intercept(slot, 0, 0, "speaker_blocked")) return;',
        [r'registry\s*\[\s*slot\s*\]\s*->\s*receiveSpeaker\s*\('])
    return '#include "MoonlightFeedbackExport.h"\n' + text


def guard_input(text):
    if HEADER_NAME in text:
        raise ValueError('Input lifecycle already guarded')
    anchor = '    DualSenseHaptics::resetSpeakerGenerationFloor();'
    destructor = 'SdlInputHandler::~SdlInputHandler()\n{'
    if text.count(anchor) != 1 or text.count(destructor) != 1:
        raise ValueError('Input session lifetime changed; review PCM registry reset')
    text = text.replace(anchor, '    xhaptics_feedback::resetPcmObservation();\n' + anchor)
    text = text.replace(destructor, destructor + '\n    xhaptics_feedback::resetPcmObservation();')
    return '#include "MoonlightFeedbackExport.h"\n' + text


def guard_steam(text):
    if HEADER_NAME in text:
        raise ValueError('Steam Controller source already guarded')
    for name, parameters, guard, required in (
        ('clSteamHaptic', 'uint16_t controllerNumber, uint8_t length, const uint8_t* report',
         '\n    if (xhaptics_feedback::intercept(controllerNumber, 0, 0, "steam_blocked")) return;',
         [r'entry\.link\s*->\s*steamHaptic\s*\(']),
        ('clSteamSettings', 'uint16_t controllerNumber, uint8_t command, uint8_t count, const uint8_t* triples',
         '\n    if (xhaptics_feedback::intercept(controllerNumber, 0, 0, "settings_blocked")) return;',
         [r'entry\.link\s*->\s*hostSettings\s*\(']),
        ('rumble', 'uint16_t controllerNumber, uint16_t lowFreqMotor, uint16_t highFreqMotor',
         '\n    if (xhaptics_feedback::intercept(controllerNumber, lowFreqMotor, highFreqMotor, "grip")) return true;',
         [r'entry\.link\s*->\s*rumble\s*\('])):
        text = insert_guard(text, 'SteamControllerHost::' + name, parameters, guard, required)
    return '#include "../MoonlightFeedbackExport.h"\n' + text


def diff(before, after, path):
    if before == after:
        return ''
    return ''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                 fromfile='a/' + path if before else '/dev/null', tofile='b/' + path))


def prepare(tree, previous=None, accept=False, pcm=False):
    tree = Path(tree).resolve()
    def git(*args):
        return subprocess.run(['git', '-C', str(tree), *args], capture_output=True,
                              check=True, timeout=15).stdout
    commit = git('rev-parse', 'HEAD').decode().strip()
    paths = (SOURCE_PATH, DUALSENSE, STEAM, INPUT) if pcm else (SOURCE_PATH, DUALSENSE, STEAM)
    original = {path: git('show', 'HEAD:' + path).decode() for path in paths}
    _, legacy = patch_source(original[SOURCE_PATH].encode())
    desired = {SOURCE_PATH: guard_gamepad(legacy, pcm), DUALSENSE: guard_dualsense(original[DUALSENSE], pcm),
               STEAM: guard_steam(original[STEAM])}
    if pcm:
        desired[INPUT] = guard_input(original[INPUT])
    hashes = {path: hashlib.sha256(text.encode()).hexdigest() for path, text in original.items()}
    changed = []
    if previous:
        old = json.loads(Path(previous).read_text()).get('audited_source_sha256')
        if not isinstance(old, dict) or not set(old) <= set(hashes):
            raise ValueError('Previous audit lacks comparable source hashes')
        changed = [path for path in hashes if hashes[path] != old.get(path)]
        if changed and not accept:
            raise ValueError('Audited source files changed; review before --accept-audited-changes: ' + ', '.join(changed))
    elif accept:
        raise ValueError('--accept-audited-changes requires --previous-manifest')
    incremental = ''
    complete = ''
    for path, text in desired.items():
        file = tree / path
        current = file.read_text()
        allowed = (original[path], text, legacy, guard_gamepad(legacy)) if path == SOURCE_PATH else (original[path], text)
        if path == DUALSENSE:
            allowed += (guard_dualsense(original[DUALSENSE]),)
        if current not in allowed:
            raise ValueError('Unrelated working changes; refusing generation for ' + path)
        complete += diff(original[path], text, path)
        incremental += diff(current, text, path)
    header = (ROOT / 'src' / HEADER_NAME).read_text()
    relative_header = 'app/streaming/input/' + HEADER_NAME
    current_header = tree / relative_header
    before = current_header.read_text() if current_header.exists() else ''
    if before and before != header:
        # An old export header is allowed only with our exact established
        # GPL header and namespace; changes are preserved in the review diff.
        if not before.startswith('// SPDX-License-Identifier: GPL-3.0-or-later\n') or 'namespace xhaptics_feedback' not in before:
            raise ValueError('Unknown existing export header; review manually')
    complete += diff('', header, relative_header)
    incremental += diff(before, header, relative_header)
    return {'source_commit': commit, 'audited_source_sha256': hashes,
            'pcm_observation_capability': pcm,
            'changed_audited_sources': changed,
            'header_sha256': hashlib.sha256(header.encode()).hexdigest(),
            'guarded_paths': ['legacy grip/trigger/adaptive', 'physical capability rumble probes',
                              'DualSense attach/PCM/speaker', 'Steam host haptic/settings/rumble'],
            'scope': 'reviewed callback paths; optional selected-slot PCM statistics receiver, not physical playback or universal HID ownership'}, complete, incremental


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--source-tree', type=Path, required=True)
    parser.add_argument('--out', type=Path, default=ROOT / 'build/moonlight-observation-patch')
    parser.add_argument('--previous-manifest', type=Path)
    parser.add_argument('--accept-audited-changes', action='store_true')
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--pcm-observation', action='store_true',
                        help='Add explicit statistics-only PCM capability and slot-lifetime guards')
    args = parser.parse_args()
    report, complete, incremental = prepare(args.source_tree, args.previous_manifest, args.accept_audited_changes,
                                             args.pcm_observation)
    if not args.check:
        output = args.out.resolve()
        if output.is_relative_to(args.source_tree.resolve()) or output.is_relative_to((ROOT / 'reference').resolve()):
            parser.error('Output must remain outside source and reference trees')
        output.mkdir(parents=True, exist_ok=True)
        (output / 'observation.patch').write_text(complete)
        (output / 'incremental.patch').write_text(incremental)
        report['complete_patch_sha256'] = hashlib.sha256(complete.encode()).hexdigest()
        report['incremental_patch_sha256'] = hashlib.sha256(incremental.encode()).hexdigest()
        (output / 'manifest.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
