# SPDX-License-Identifier: GPL-3.0-or-later
"""Rebase-friendly feedback-only patch for Moonlight/Nonary VRR source trees.

The output is a patched gamepad.cpp, our header, and a reviewable unified diff.
Only validated feedback entry points are changed; original bodies, input and
VRR rendering code remain byte-identical. --check never writes a patch or edits
the source checkout. Extra VRR PCM/haptic paths are explicitly NOT intercepted.
"""
import argparse
import difflib
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SOURCE_URL = 'https://raw.githubusercontent.com/moonlight-stream/moonlight-qt/v6.2.0/app/streaming/input/gamepad.cpp'
SOURCE_SHA256 = '4c7f83d38335eb9131205fc0ac1ca56c85bf973a08fce650427c8b044a3e2f86'
SOURCE_PATH = 'app/streaming/input/gamepad.cpp'
HEADER_NAME = 'MoonlightFeedbackExport.h'
DEFAULT_REPO = 'Nonary/moonlight-qt'


def code_only(text):
    """Mask comments/string contents without moving C++ source offsets."""
    tokens = re.compile(r'//[^\n]*|/\*.*?\*/|R"([^\s()\\]{0,16})\(.*?\)\1"|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S)
    return tokens.sub(lambda m: ''.join('\n' if c == '\n' else ' ' for c in m.group()), text)


def body_end(masked, start):
    depth, end = 1, start
    while end < len(masked) and depth:
        depth += (masked[end] == '{') - (masked[end] == '}')
        end += 1
    if depth:
        raise ValueError('Unbalanced feedback function')
    return end


def feedback_entries(text):
    if HEADER_NAME in text or 'xhaptics_feedback::intercept' in text:
        raise ValueError('Source already contains the feedback patch; start from a clean upstream checkout')
    masked = code_only(text)
    targets = (
        ('rumble', 'unsigned short controllerNumber, unsigned short lowFreqMotor, unsigned short highFreqMotor',
         'SDL_GameControllerRumble', '\n    if (xhaptics_feedback::intercept(controllerNumber, lowFreqMotor, highFreqMotor, "grip")) return;'),
        ('rumbleTriggers', 'uint16_t controllerNumber, uint16_t leftTrigger, uint16_t rightTrigger',
         'SDL_GameControllerRumbleTriggers', '\n    if (xhaptics_feedback::intercept(controllerNumber, leftTrigger, rightTrigger, "trigger")) return;'),
        ('setAdaptiveTriggers', 'uint16_t controllerNumber, DualSenseOutputReport *report',
         'SDL_GameControllerSendEffect', '\n    if (xhaptics_feedback::intercept(controllerNumber, 0, 0, "adaptive_blocked")) {\n'
         '        SDL_free(report);\n        return;\n    }'))
    entries = []
    for name, parameters, physical_exit, insertion in targets:
        declarations = list(re.finditer(r'\bvoid\s+SdlInputHandler\s*::\s*' + name + r'\s*\(([^()]*)\)\s*\{', masked))
        if len(declarations) != 1:
            raise ValueError('Expected exactly one feedback definition: ' + name + '; review upstream changes')
        match = declarations[0]
        if re.sub(r'\s+', '', match.group(1)) != re.sub(r'\s+', '', parameters):
            raise ValueError('Feedback signature changed: ' + name + '; review types and ownership before adapting')
        end = body_end(masked, match.end())
        body = masked[match.end():end]
        if not re.search(r'\b' + physical_exit + r'\s*\(', body):
            raise ValueError('Expected physical feedback exit missing in ' + name + '; review new upstream routing')
        if name == 'setAdaptiveTriggers' and not re.search(r'\bSDL_free\s*\(\s*report\s*\)', body):
            raise ValueError('Adaptive report ownership changed; refusing to add an unsafe free')
        entries.append((match.end(), insertion, name))
    return entries


def patch_source(raw):
    text = raw.decode('utf-8')
    if len(raw) > 256 * 1024 or '\x00' in text:
        raise ValueError('Unexpected gamepad.cpp size/encoding')
    original = text
    for offset, insertion, _ in sorted(feedback_entries(text), reverse=True):
        text = text[:offset] + insertion + text[offset:]
    text = '#include "' + HEADER_NAME + '"\n' + text
    return original, text


def git_metadata(tree, source):
    def git(*args):
        return subprocess.run(['git', '-C', str(tree), *args], capture_output=True,
                              text=True, check=True, timeout=10).stdout.strip()
    revision = git('rev-parse', '--verify', 'HEAD')
    if not re.fullmatch(r'[0-9a-f]{40,64}', revision):
        raise ValueError('Cannot determine checkout commit')
    relative = source.relative_to(tree).as_posix()
    return {'type': 'checkout', 'tree': str(tree), 'commit': revision,
            'source_path': relative, 'source_dirty': bool(git('status', '--porcelain', '--', relative))}


def download_source(repository, ref):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository) or not ref:
        raise ValueError('Expected GitHub owner/repository and a nonempty ref')
    url = 'https://api.github.com/repos/' + repository + '/commits/' + urllib.parse.quote(ref, safe='')
    request = urllib.request.Request(url, headers={'User-Agent': 'flydigi-feedback-source-audit'})
    with urllib.request.urlopen(request, timeout=20) as response:
        commit = json.load(response)['sha']
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('Cannot resolve immutable source commit')
    url = 'https://raw.githubusercontent.com/' + repository + '/' + commit + '/' + SOURCE_PATH
    with urllib.request.urlopen(url, timeout=20) as response:
        raw = response.read(256 * 1024 + 1)
    return raw, {'type': 'download', 'repository': repository, 'requested_ref': ref,
                 'commit': commit, 'source': url}


def source_report(raw, origin):
    text = raw.decode('utf-8')
    masked = code_only(text)
    extra = [name for name in ('DualSenseHaptics', 'ControllerHaptics', 'SteamControllerHost') if name in masked]
    bodies = {name: hashlib.sha256(text[offset:body_end(masked, offset)].encode()).hexdigest()
              for offset, _, name in feedback_entries(text)}
    return {**origin, 'source_sha256': hashlib.sha256(raw).hexdigest(),
            'feedback_body_sha256': bodies,
            'matches_official_v6_2_0': hashlib.sha256(raw).hexdigest() == SOURCE_SHA256,
            'checked_feedback_entries': ['rumble', 'rumbleTriggers', 'setAdaptiveTriggers'],
            'additional_haptics_detected': extra,
            'scope': 'three legacy feedback entries only; not all VRR haptic/PCM paths',
            'warning': 'Do not mix physical output until other PCM/speaker/driver feedback routes are audited and disabled for the selected controller.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--source', type=Path, help='Read a compatible gamepad.cpp without modifying it')
    source.add_argument('--source-tree', type=Path, help='Read an upstream/VRR Git checkout and record its actual commit')
    source.add_argument('--download-source', action='store_true', help='Resolve a GitHub ref once and read its immutable source file')
    parser.add_argument('--repo', default=DEFAULT_REPO, help='GitHub owner/repository for explicit download (default Nonary/moonlight-qt)')
    parser.add_argument('--ref', default='master', help='Branch/tag/commit for explicit download; resolved commit recorded')
    parser.add_argument('--check', action='store_true', help='Check compatibility only; do not generate or edit files')
    parser.add_argument('--previous-manifest', type=Path, help='Compare feedback bodies with the previous prepared revision')
    parser.add_argument('--accept-feedback-changes', action='store_true',
                        help='Explicitly accept reviewed feedback-body changes relative to --previous-manifest')
    parser.add_argument('--out', type=Path, default=ROOT/'build/moonlight-feedback-patch')
    args = parser.parse_args()
    tree = args.source_tree.resolve() if args.source_tree else None
    if args.download_source:
        raw, origin = download_source(args.repo, args.ref)
    else:
        path = tree / SOURCE_PATH if tree else args.source.resolve()
        raw = path.read_bytes()
        origin = git_metadata(tree, path) if tree else {'type': 'local-file', 'source': str(path), 'commit': None}
    before, after = patch_source(raw)
    report = source_report(raw, origin)
    if args.accept_feedback_changes and not args.previous_manifest:
        parser.error('--accept-feedback-changes requires --previous-manifest')
    if args.previous_manifest:
        previous = json.loads(args.previous_manifest.read_text())
        hashes = previous.get('feedback_body_sha256')
        if not isinstance(hashes, dict) or set(hashes) != set(report['feedback_body_sha256']):
            parser.error('Previous manifest lacks comparable feedback-body hashes; prepare/review a format2 baseline first')
        changed = [name for name, value in report['feedback_body_sha256'].items() if value != hashes[name]]
        report['previous_source_commit'] = previous.get('commit')
        report['changed_feedback_bodies'] = changed
        report['feedback_changes_explicitly_accepted'] = bool(changed and args.accept_feedback_changes)
        if changed and not args.accept_feedback_changes:
            parser.error('Upstream feedback bodies changed: ' + ', '.join(changed) +
                         '. Review the upstream diff, then explicitly use --accept-feedback-changes; no files written')
    if args.check:
        print(json.dumps({'compatible': True, **report}, ensure_ascii=False, indent=2))
        return 0
    output = args.out.resolve()
    if output.is_relative_to((ROOT/'reference').resolve()):
        parser.error('Do not write patched files inside reference/')
    if tree and output.is_relative_to(tree):
        parser.error('Keep generated patch output outside the upstream checkout')
    output.mkdir(parents=True, exist_ok=True)
    target = output/'gamepad.cpp'
    if args.source and target == args.source.resolve():
        parser.error('Output must not overwrite the original source')
    target.write_text(after)
    shutil.copyfile(ROOT/'src/MoonlightFeedbackExport.h', output/'MoonlightFeedbackExport.h')
    patch = ''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
        fromfile='a/app/streaming/input/gamepad.cpp', tofile='b/app/streaming/input/gamepad.cpp'))
    (output/'gamepad.patch').write_text(patch)
    header = (ROOT/'src'/HEADER_NAME).read_text()
    header_patch = ''.join(difflib.unified_diff([], header.splitlines(True),
        fromfile='/dev/null', tofile='b/app/streaming/input/' + HEADER_NAME))
    (output/'feedback.patch').write_text(patch + header_patch)
    (output/'manifest.json').write_text(json.dumps({
        **report, 'patch_format': 2,
        'patched_sha256':hashlib.sha256(after.encode()).hexdigest(),
        'header_sha256':hashlib.sha256(header.encode()).hexdigest(),
        'patch_sha256':hashlib.sha256((patch + header_patch).encode()).hexdigest(),
        'input_handlers_modified':False, 'installed_binary_modified':False,
        'mode':'selected-player legacy feedback export/suppression; other VRR haptics NOT controlled; no mixer integration'},indent=2)+'\n')
    print(output)


if __name__ == '__main__':
    main()
