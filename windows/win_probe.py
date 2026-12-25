# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline Windows IPC smoke test. No HID enumeration or output."""
from pathlib import Path
import subprocess
import time
import tempfile
from contextlib import closing
from win_pipe import PipeConsumer
from motor_transport import live_report_allowed
from trigger_route import encode, MUTE


def check_moonlight(exe):
    if not exe.is_file():
        print('Offline package: Moonlight.exe missing')
        return
    binary = exe.read_bytes()
    markers = (b'XHAPTICS_AUDIO_DSP', b'XHAPTICS_PIPE_SERVER', b'XHAPTICS_FEEDBACK_PCM_CONTINUOUS',
               b'XHAPTICS_TRIGGER_PRESSURE', b'XHAPTICS_FEEDBACK_PLAYER', b'XHAPTICS_FEEDBACK_SOCKET')
    if not all(marker in binary for marker in markers):
        raise RuntimeError('Expected a patched Moonlight build')
    # Keep any startup logs and portable preferences outside the release.
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, 'portable.dat').touch()
        process = subprocess.run([str(exe.resolve()), '--help'], cwd=folder, timeout=15,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if process.returncode or b'stream' not in process.stdout:
        raise RuntimeError(f'Moonlight startup check failed ({process.returncode})')
    print('PASS: patched Moonlight.exe and CLI startup')


def check():
    check_moonlight(Path(__file__).parent/'Moonlight'/'Moonlight.exe')
    with closing(PipeConsumer(.1, triggers=True)) as pipe:
        with subprocess.Popen([str(Path(__file__).with_name('probe.exe'))], env=pipe.environment(),
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as child:
            pipe.child = child
            end = time.perf_counter()+5
            while child.poll() is None and time.perf_counter() < end and pipe.stats['accepted'] < 12:
                pipe.poll(.003)
            print(pipe.stats)
            if (child.wait(timeout=2) or pipe.stats['accepted'] != 12 or pipe.stats['rejected']
                    or pipe.stats.get('pressure_events') != 1 or pipe.pressure.values != (73, 219)
                    or pipe.stats.get('rumble_events') != 1 or pipe.source != 'pcm'
                    or len(pipe.feed.ready) < 24 or any(a or b for a, b in pipe.feed.ready)):
                raise RuntimeError('Windows feedback check failed')
        # Run a synthetic full-scale actuator block through the actual mapper
        # and wire admission checks, without opening a controller.
        pipe.feed.reset_mapping()
        pipe.feed.push_frames([(32767, -32768)] * 1920)
        pairs = pipe.feed.take(8)
        frame = encode(pairs, MUTE, [0]*8)
        if not live_report_allowed(bytes([0]) + frame) or not any(l > 0 and r < 0 for l, r in pairs):
            raise RuntimeError('PCM mapper / report guard failed')
    with closing(PipeConsumer(.3, triggers=True, dsp='game')) as pipe:
        with subprocess.Popen([str(Path(__file__).with_name('probe.exe'))], env=pipe.environment(),
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as child:
            pipe.child = child
            end = time.perf_counter()+5
            # Windows Sleep(5) can span a full system timer tick. Read each
            # batch immediately instead of requiring 8 packets to stay fresh.
            pairs = []
            while child.poll() is None and time.perf_counter() < end and pipe.stats.get('dsp_packets', 0) < 8:
                pipe.poll(.003)
                while len(pipe.feed.ready) >= 8:
                    pairs.extend(pipe.feed.take(8))
            if (child.wait(timeout=2) or len(pairs) != 40 or pipe.stats['rejected']
                    or pipe.stats.get('pressure_events') != 1 or pipe.stats['accepted']
                    or not any(l for l, r in pairs) or any(r for l, r in pairs)):
                raise RuntimeError('Windows DSP check failed')
    print('PASS: Windows DSP filter, 48:1 decimation and channel isolation')
    print('PASS: Windows pipe, PID, LT/RT, PCM and rumble priority (no device output)')


if __name__ == '__main__':
    check()
