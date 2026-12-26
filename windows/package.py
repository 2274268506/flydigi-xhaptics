# SPDX-License-Identifier: GPL-3.0-or-later
"""Assemble a portable x64 directory from pinned runtime archives."""
import hashlib
from pathlib import Path
import shutil
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    'py.zip': '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3',
    'hidapi-0.14.0.post4-cp312-cp312-win_amd64.whl': '8d924bd002a1c17ca51905b3b7b3d580e80ec211a9b8fe4667b73db0ff9e9b54',
    'numpy-2.2.6-cp312-cp312-win_amd64.whl': 'c1f9540be57940698ed329904db803cf7a402f3fc200bfe599334c9bd84a40b2',
}
MODULES = '''pcm_live_consumer moonlight_feedback feedback_protocol adaptive_trigger_map
haptic_pcm_record pcm_grip_map convert_haptic_pcm dynamics safety_limits offline_grip_mix
pcm_source rumble_mapping trigger_curve trigger_motor haptic_quality pcm_output pcm_parameters pcm_telemetry log_rotate
session_record pressure_mix trigger_mode binary_trigger_gate trigger_route output_accounting
device_output_session controller_selection grip_probe readonly_snapshot motor_transport vad voice_gate
session_errors duty_guard dsp_content native_rumble dsp_mix_policy'''.split()


def assemble(cache, out):
    out.mkdir(parents=True, exist_ok=True)
    runtime = out/'runtime'
    if runtime.exists():
        raise FileExistsError('Choose a fresh output directory')
    for filename, sha in FILES.items():
        archive = cache/filename
        if hashlib.sha256(archive.read_bytes()).hexdigest() != sha:
            raise ValueError('Invalid archive: ' + filename)
        with zipfile.ZipFile(archive) as z:
            z.extractall(runtime)
    (runtime/'python312._pth').write_text('python312.zip\n.\n..\n../tools\n', encoding='ascii')
    (out/'tools/flydigi').mkdir(parents=True, exist_ok=True)
    (out/'tools/flydigi/__init__.py').write_text('')
    shutil.copy(ROOT/'reference/openflydigi/flydigi/gpa6.py', out/'tools/flydigi')
    for name in MODULES:
        shutil.copy(ROOT/'tools'/(name+'.py'), out/'tools')
    for name in ('LICENSE', 'NOTICE.txt'):
        shutil.copy(ROOT/name, out)
    for pattern in ('win_*.py', '*.cmd', '*.md', '*.html'):
        for source in (ROOT/'windows').glob(pattern):
            shutil.copy(source, out)
    (out/'tests').mkdir(exist_ok=True)
    shutil.copy(ROOT/'tests/test_windows_client.py', out/'tests')
    shutil.copy(ROOT/'tests/test_windows_web.py', out/'tests')
    for name in ('probe.exe', 'hpss.exe', 'Go-LICENSE.txt', 'Gonum-LICENSE.txt', 'OpenFlydigi-MIT.txt'):
        shutil.copy(cache/name, out)
    (out/'source').mkdir(exist_ok=True)
    for name in ('MoonlightFeedbackExport.h', 'SelectTouchpad.h', 'AudioHaptics.h'):
        shutil.copy(ROOT/'src'/name, out/'source')
    for name in ('probe.cpp', 'hpss.go', 'moonlight.patch', 'build.ps1', 'package.py', 'smoke_tray.py'):
        shutil.copy(ROOT/'windows'/name, out/'source')


if __name__ == '__main__':
    assemble(*map(Path, sys.argv[1:]))
