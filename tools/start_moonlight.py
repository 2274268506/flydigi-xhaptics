#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Launch a selected Moonlight application-playback audio profile.

No automatic remote-game inference. Capture/DSP only unless --run is given.
Every launch resolves the current unique playback serial; no hot switching.
"""
import argparse
import json
import math
import signal
from pathlib import Path
import subprocess
import sys

from live_grip import ROOT, playback_nodes
from audio_sources import source_settings, resolve_source
from native_proxy import require_overlay_available
from haptic_quality import MODES as PEAK_SHAPING_MODES
from safety_limits import SAMPLE_CAP
from dsp_content import read_mode
from dsp_mix_policy import from_profile as dsp_policy_from_profile
from trigger_policy import trigger_mode_args as pcm_trigger_mode_args, independent_dsp_profile
from pcm_parameters import GRIP_GAIN, GRIP_BOOST, TRIGGER_GAIN, RUMBLE_TRIGGER_MULTIPLIER, DSP_TRIGGER_MULTIPLIER


def resolve(path):
    result = Path(path)
    return result if result.is_absolute() else ROOT / result


def pcm_gain_from_profile(profile, default=0.3):
    """Return profile['pcm_grip_gain'] when present and valid, else the default.

    Invalid values are refused, not silently replaced, so a bad profile cannot
    change the output level without notice.
    """
    if 'pcm_grip_gain' not in profile:
        return default
    return GRIP_GAIN.validate(profile['pcm_grip_gain'])




def build_pcm_command(profile, run=False, rumble_off=False, seconds=None, *, pcm_socket,
                      pcm_gain=0.3, pcm_wait=300.0, pcm_direct=True):
    """Grip-only PCM round: same safety gates as build_command, no playback-stream lookup.

    live_grip binds pcm_socket and waits there before any device admission. By default
    (pcm_direct=True) the Moonlight client sends PCM straight to it, with kernel-credential
    PID checks. pcm_direct=False keeps the observer-forwarded path for debugging.
    Trigger output is not part of this path.
    """
    if profile.get('schema') != 1 or profile.get('kind') != 'experimental-audio-only-grip-profile':
        raise ValueError('Unsupported experimental profile schema')
    if profile.get('sample_cap') != SAMPLE_CAP or profile.get('native_rumble_mix') is not False:
        raise ValueError('Profile requests an unimplemented or unverified output path')
    if profile.get('native_rumble_mode', 'off') != 'off':
        raise ValueError('PCM grip rounds require native_rumble_mode off')
    if run and not rumble_off:
        raise ValueError('--run requires --rumble-off after disabling the source application native rumble')
    duration = profile['default_seconds'] if seconds is None else seconds
    if isinstance(duration, bool) or not isinstance(duration, int) or not 1 <= duration <= 30:
        raise ValueError('Experimental duration must be 1..30 seconds')
    if isinstance(pcm_gain, bool) or not isinstance(pcm_gain, (int, float)) or not math.isfinite(pcm_gain) \
            or not 0 < pcm_gain <= 1.0:
        raise ValueError('pcm_gain must be finite and within (0, 1.0]')
    if isinstance(pcm_wait, bool) or not isinstance(pcm_wait, (int, float)) or not math.isfinite(pcm_wait) \
            or not 2 <= pcm_wait <= 300:
        raise ValueError('pcm_wait must be within 2..300 seconds')
    if not isinstance(pcm_direct, bool):
        raise ValueError('pcm_direct must be a boolean')
    for key in ('preset', 'auto_gain', 'baseline'):
        if not resolve(profile[key]).is_file():
            raise ValueError('Profile resource unavailable: ' + str(resolve(profile[key])))
    cmd = [sys.executable, str(ROOT / 'tools/live_grip.py'), '--grip-source', 'pcm',
           '--pcm-socket', str(pcm_socket), '--pcm-gain', str(pcm_gain), '--pcm-wait', str(pcm_wait),
           *(['--pcm-direct'] if pcm_direct else []),
           '--preset', str(resolve(profile['preset'])), '--auto-gain', str(resolve(profile['auto_gain'])),
           '--baseline', str(resolve(profile['baseline'])), '--seconds', str(duration),
           '--label', profile['name'] + ' (PCM grip round)']
    if not isinstance(profile.get('pcm_rumble_fallback', True), bool):
        raise ValueError('pcm_rumble_fallback must be a boolean')
    if profile.get('pcm_rumble_fallback', True) is False:
        cmd.append('--no-pcm-rumble-fallback')
    boost = GRIP_BOOST.read(profile)
    if boost > 1:
        cmd += ['--pcm-grip-boost', str(float(boost))]
    pcm_trigger = profile.get('pcm_trigger', False)
    multiplier = RUMBLE_TRIGGER_MULTIPLIER.read(profile)
    if not isinstance(pcm_trigger, bool):
        raise ValueError('pcm_trigger must be a boolean')
    if pcm_trigger:
        if profile.get('pressure_linked') is not True:
            raise ValueError('pcm_trigger requires pressure_linked (trigger output is gated by pressure)')
        trigger_gain = TRIGGER_GAIN.read(profile)
        cmd += ['--pcm-trigger', '--pcm-trigger-gain', str(float(trigger_gain)), '--pressure-linked']
        cmd += pcm_trigger_mode_args(profile)
        if multiplier != 1:
            cmd += ['--pcm-rumble-trigger-multiplier', str(float(multiplier))]
    peak_shaping = profile.get('peak_shaping', 'hard')
    if peak_shaping not in PEAK_SHAPING_MODES:
        raise ValueError('peak_shaping must be hard or soft')
    if peak_shaping != 'hard':
        cmd += ['--peak-shaping', peak_shaping]       # PCM path honours it since 2026-12-09
    if rumble_off:
        cmd.append('--moonlight-rumble-off')
    if run:
        cmd.append('--run')
    return cmd

def dsp_mix_args(profile):
    policy = dsp_policy_from_profile(profile)
    return ['--dsp-mix-policy', policy]


def native_trigger_args(profile):
    """Use independent DSP settings, with per-field fallback for older profiles."""
    profile = independent_dsp_profile(profile)
    enabled = profile.get('dsp_rumble_trigger', False)
    if not isinstance(enabled, bool):
        raise ValueError('dsp_rumble_trigger must be a boolean')
    if not enabled:
        return []
    if profile.get('pressure_linked') is not True:
        raise ValueError('Native trigger transfer requires pressure_linked')
    trigger_gain = profile.get('trigger_gain', .5333)
    if (isinstance(trigger_gain, bool) or not isinstance(trigger_gain, (int, float))
            or not math.isfinite(trigger_gain) or not .01 <= trigger_gain <= 1):
        raise ValueError('Invalid bounded trigger gain')
    return ['--native-trigger-transfer', '--trigger-gain', str(trigger_gain),
            '--pcm-rumble-trigger-multiplier', str(DSP_TRIGGER_MULTIPLIER.read(profile)),
            *pcm_trigger_mode_args(profile, prefix='dsp_rumble_trigger')]


def build_command(profile, nodes, run=False, rumble_off=False, seconds=None, *,
                  grip_preset=None, trigger_preset=None, auto_gain=None, duty_guard=None, voice_vad=None):
    if (grip_preset is not None or trigger_preset is not None or auto_gain is not None or duty_guard is not None
            or voice_vad is not None):
        profile = dict(profile)
        if grip_preset is not None:
            profile['preset'] = str(grip_preset)
        if auto_gain is not None:
            profile['auto_gain'] = str(auto_gain)
        if trigger_preset is not None:
            profile['trigger_preset'] = str(trigger_preset)
        if duty_guard is not None:
            profile['duty_guard'] = duty_guard
        if voice_vad is not None:
            profile['voice_vad'] = voice_vad
    if profile.get('schema') != 1 or profile.get('kind') != 'experimental-audio-only-grip-profile':
        raise ValueError('Unsupported experimental profile schema')
    if profile.get('sample_cap') != SAMPLE_CAP or profile.get('native_rumble_mix') is not False:
        raise ValueError('Profile requests an unimplemented or unverified output path')
    native_mode = profile.get('native_rumble_mode', 'off')
    if native_mode not in ('off', 'overlay'):
        raise ValueError('native_rumble_mode must be off or overlay')
    if native_mode == 'overlay':
        require_overlay_available()
    native_gain = profile.get('native_rumble_gain', .5)
    if isinstance(native_gain, bool) or not isinstance(native_gain, (int, float)) or not math.isfinite(native_gain) or not 0 <= native_gain <= 1:
        raise ValueError('native_rumble_gain must be within 0..1')
    if native_mode == 'overlay' and not profile.get('grip_output', True):
        raise ValueError('Native overlay requires grip output enabled')
    trigger_enabled = profile.get('trigger_output', False)
    if not isinstance(trigger_enabled, bool):
        raise ValueError('trigger_output must be a boolean')
    if trigger_enabled and profile.get('trigger_sample_cap', SAMPLE_CAP) != SAMPLE_CAP:
        raise ValueError('Trigger sample cap must stay at %s' % SAMPLE_CAP)
    gain = profile['gain']
    if isinstance(gain, bool) or not isinstance(gain, (int, float)) or not math.isfinite(gain) or not 0.01 <= gain <= 1:
        raise ValueError('Invalid bounded gain')
    if profile.get('voice_suppression') is not False:
        raise ValueError('Voice suppression is not implemented')
    source_mode, _, _, _ = source_settings(profile)
    if source_mode != 'application':
        raise ValueError('Global/system audio mode was removed; select the Moonlight playback stream')
    target = resolve_source(profile, nodes)
    if run and not rumble_off:
        raise ValueError('--run requires --rumble-off after disabling the source application native rumble')
    duration = profile['default_seconds'] if seconds is None else seconds
    if isinstance(duration, bool) or not isinstance(duration, int) or not 1 <= duration <= 30:
        raise ValueError('Experimental duration must be 1..30 seconds')
    for key in ('preset', 'auto_gain', 'baseline'):
        if not resolve(profile[key]).is_file():
            raise ValueError('Profile resource unavailable: ' + str(resolve(profile[key])))
    trigger_args = []
    if trigger_enabled:
        trigger_preset = profile.get('trigger_preset')
        if not isinstance(trigger_preset, str) or not resolve(trigger_preset).is_file():
            raise ValueError('Trigger preset unavailable: ' + str(trigger_preset))
        trigger_gain = profile.get('trigger_gain')
        if (isinstance(trigger_gain, bool) or not isinstance(trigger_gain, (int, float))
                or not math.isfinite(trigger_gain) or not 0.01 <= trigger_gain <= 1):
            raise ValueError('Invalid bounded trigger gain')
        trigger_mode = profile.get('trigger_mode', 'both')
        if trigger_mode not in ('auto', 'both', 'stereo', 'left', 'right'):
            raise ValueError('Unsupported trigger route mode: ' + str(trigger_mode))
        trigger_args = ['--trigger-preset', str(resolve(trigger_preset)),
                        '--trigger-gain', str(trigger_gain), '--trigger-mode', trigger_mode]
    cmd = [sys.executable, str(ROOT / 'tools/live_grip.py'), '--serial', str(target['serial']),
           '--preset', str(resolve(profile['preset'])), '--auto-gain', str(resolve(profile['auto_gain'])),
           '--baseline', str(resolve(profile['baseline'])), '--seconds', str(duration),
            '--gain', str(gain), '--label', profile['name'] + ' (manually selected profile)']
    pressure_linked = profile.get('pressure_linked', False)
    if not isinstance(pressure_linked, bool):
        raise ValueError('pressure_linked must be a boolean')
    duty_guard = profile.get('duty_guard', False)
    if not isinstance(duty_guard, bool):
        raise ValueError('duty_guard must be a boolean')
    voice_vad = profile.get('voice_vad', False)
    if not isinstance(voice_vad, bool):
        raise ValueError('voice_vad must be a boolean')
    voice_profile = profile.get('voice_filter_profile', 'balanced')
    if voice_profile not in ('balanced', 'moderate', 'strong'):
        raise ValueError('voice_filter_profile must be balanced, moderate or strong')
    grip_enabled = profile.get('grip_output', True)
    if not isinstance(grip_enabled, bool):
        raise ValueError('grip_output must be a boolean')
    cmd += ['--dsp-content-mode', read_mode(profile)]
    cmd += trigger_args
    if pressure_linked:
        cmd.append('--pressure-linked')
    if duty_guard:
        cmd.append('--duty-guard')
    if voice_vad:
        cmd += ['--voice-vad', '--voice-filter-profile', voice_profile]
    if not grip_enabled:
        cmd.append('--no-grip')
    peak_shaping = profile.get('peak_shaping', 'hard')
    if peak_shaping not in PEAK_SHAPING_MODES:
        raise ValueError('peak_shaping must be hard or soft')
    if peak_shaping != 'hard':
        cmd += ['--peak-shaping', peak_shaping]
    if native_mode == 'overlay':
        cmd += ['--native-rumble-mode', 'overlay', '--native-rumble-gain', str(native_gain)]
        cmd += dsp_mix_args(profile)
        cmd += native_trigger_args(profile)
    isolate_writes = profile.get('isolate_writes', False)
    if not isinstance(isolate_writes, bool):
        raise ValueError('isolate_writes must be a boolean')
    if isolate_writes:
        raise ValueError('isolate_writes is unsupported: the controller claim is held by the session thread; '
                         'a separate writer process is required')
    if rumble_off:
        cmd.append('--moonlight-rumble-off')
    if run:
        cmd.append('--run')
    return cmd


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', type=Path, default=ROOT / 'profiles/generic-audio-trigger-candidate.json')
    parser.add_argument('--seconds', type=int)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--rumble-off', action='store_true', help='User confirms native Moonlight rumble is disabled')
    parser.add_argument('--native-rumble-virtual-only', action='store_true',
                        help='Confirm native feedback targets only the project virtual controller')
    parser.add_argument('--grip-preset', type=Path, help='Override the profile grip preset')
    parser.add_argument('--trigger-preset', type=Path, help='Override the profile trigger preset')
    parser.add_argument('--auto-gain', type=Path, help='Override the profile auto-gain preset')
    parser.add_argument('--duty-guard', action='store_true', default=None, help='Enable the motor duty guard')
    parser.add_argument('--voice-vad', action='store_true', default=None, help='Run the heuristic voice detector and gate output')
    parser.add_argument('--print-command', action='store_true', help='Inspect resolved JSON argv only; never starts capture/output')
    args = parser.parse_args()
    try:
        # The launcher may run from any directory; relative profile names are
        # project-relative, like the profile's own preset/baseline resources.
        profile = json.loads(resolve(args.profile).read_text())
        command = build_command(profile, playback_nodes(), args.run, args.rumble_off, args.seconds,
                                grip_preset=args.grip_preset, trigger_preset=args.trigger_preset,
                                auto_gain=args.auto_gain, duty_guard=args.duty_guard, voice_vad=args.voice_vad)
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))
    if args.print_command:
        print(json.dumps(command, ensure_ascii=False, indent=2))
        return 0
    if profile.get('native_rumble_mode', 'off') == 'overlay':
        if not args.run:
            parser.error('Native overlay requires explicit --run; use --print-command for inspection')
        if not args.native_rumble_virtual_only:
            parser.error('Native overlay requires --native-rumble-virtual-only confirmation')
        command = [sys.executable, str(ROOT / 'tools/live_supervisor.py'), '--profile', str(resolve(args.profile)),
                   '--cycles', '1', '--seconds', str(args.seconds or profile['default_seconds']), '--run', '--rumble-off',
                   '--native-rumble-virtual-only']
        for flag, value in (('--grip-preset', args.grip_preset), ('--trigger-preset', args.trigger_preset),
                            ('--auto-gain', args.auto_gain)):
            if value is not None:
                command += [flag, str(value)]
        if args.duty_guard: command.append('--duty-guard')
        if args.voice_vad: command.append('--voice-vad')
    print(profile['name'] + ': ' + ('bounded hardware output' if args.run else 'capture/DSP only'), flush=True)
    child = subprocess.Popen(command)
    def forward(sig, _):
        try:
            child.send_signal(sig)
        except ProcessLookupError:
            pass
    old = {sig: signal.signal(sig, forward) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        return child.wait()
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)


if __name__ == '__main__':
    raise SystemExit(main())
