#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reapply the PCM-only Select mapping to compatible VRR sources. Dry-run by default."""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = (
    ('#include "MoonlightFeedbackExport.h"\n',
     '#include "MoonlightFeedbackExport.h"\n#include "SelectTouchpad.h"\n'),
    ('    int buttons = state->buttons;\n    if (state->clickpadButtonEmulationEnabled) {',
     "    const bool pcmTouchpad = xhaptics_feedback::pcmOptIn(state->index);\n"
     "    int buttons = selectToTouchpad(state->buttons, BACK_FLAG, TOUCHPAD_FLAG, pcmTouchpad);\n"
     "    if (!pcmTouchpad && state->clickpadButtonEmulationEnabled) {"),
    ('    uint8_t type = moonlightControllerType(state->controller);\n',
     '    uint8_t type = moonlightControllerType(state->controller);\n'
     '    if (xhaptics_feedback::pcmOptIn(state->index)) {\n'
     '        supportedButtonFlags = (supportedButtonFlags & ~BACK_FLAG) | TOUCHPAD_FLAG;\n    }\n'),
)


def patched_source(source):
    # Upgrade the previous local patch, which used the Share/Mic flag.
    source = source.replace('selectToTouchpad(state->buttons, BACK_FLAG, MISC_FLAG, pcmTouchpad)',
                            'selectToTouchpad(state->buttons, BACK_FLAG, TOUCHPAD_FLAG, pcmTouchpad)')
    source = source.replace('supportedButtonFlags = (supportedButtonFlags & ~BACK_FLAG) | MISC_FLAG;',
                            'supportedButtonFlags = (supportedButtonFlags & ~BACK_FLAG) | TOUCHPAD_FLAG;')
    for old, new in PATCHES:
        if source.count(new) == 1:
            continue
        if source.count(old) != 1:
            raise ValueError('Unsupported or ambiguous gamepad source; no files changed')
        source = source.replace(old, new, 1)
    return source


def sync(source_root, apply=False):
    target = source_root / 'app/streaming/input/gamepad.cpp'
    original = target.read_text()
    updated = patched_source(original)
    header = ROOT / 'src/SelectTouchpad.h'
    installed = target.with_name(header.name)
    changed = original != updated or not installed.exists() or installed.read_bytes() != header.read_bytes()
    if apply and changed:
        installed.write_bytes(header.read_bytes())
        target.write_text(updated)  # Also makes the includer stale for incremental builds.
    return {'needs_update': changed, 'applied': bool(apply and changed)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, default=ROOT / 'build/moonlight-vrr-source')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(sync(args.source_root, args.apply))
