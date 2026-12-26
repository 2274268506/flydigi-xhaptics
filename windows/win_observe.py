# SPDX-License-Identifier: GPL-3.0-or-later
"""Observe Moonlight feedback without opening a controller or an output session."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import subprocess
import time

from win_pipe import PipeConsumer


def stream_ends(lines):
    """Summarize only known SDL events, never forward arbitrary log contents."""
    start = None
    for line in lines:
        match = re.match(r'^(\d+):(\d\d):(\d\d) - SDL (?:Info|Error) \(0\): (.*)$', line)
        if not match:
            continue
        hours, minutes, seconds, event = match.groups()
        now = int(hours)*3600 + int(minutes)*60 + int(seconds)
        if event == 'Starting control stream...':
            start = now
            reason = None
            audio = None
        elif start is not None:
            if result := re.fullmatch(r'Server notified termination reason: (0x[0-9a-fA-F]{8})', event):
                reason = result.group(1)
            elif result := re.fullmatch(r'Received first audio packet after (\d+) ms', event):
                audio = int(result.group(1))
            elif event == 'Quit event received':
                yield dict(duration_s=now-start, server_code=reason, first_audio_ms=audio)
                start = None


def signal_status(packets, nonzero):
    if not packets:
        return 'no_packets'
    return 'signal' if nonzero else 'silent'


def snapshot(pipe, start):
    counts = {key: pipe.stats.get(key, 0) for key in (
        'accepted', 'nonzero_packets', 'dsp_packets', 'dsp_signal',
        'rumble_events', 'pressure_events', 'rejected')}
    total, signal = ('dsp_packets', 'dsp_signal') if pipe.dsp else ('accepted', 'nonzero_packets')
    packets = counts[total] - start.get(total, 0)
    nonzero = counts[signal] - start.get(signal, 0)
    return dict(connected=pipe.connected, stream=pipe.stream_active,
                serial=pipe.stream_serial, pad=pipe.pad_instance,
                session_packets=packets, session_nonzero=nonzero,
                session_status=signal_status(packets, nonzero),
                reasons=dict(pipe.stats['reject_reasons']), **counts)


def monitor(pipe, report, stop=None):
    last = None
    start = {}
    due = 0
    while pipe.child.poll() is None:
        if stop is not None and stop.is_set():
            return 0
        try:
            pipe.poll(.005 if pipe.connected else .02)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 109:
                raise
            try:
                pipe.child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                raise RuntimeError('反馈管道断开，请退出 Moonlight 后重试') from exc
            break
        while len(pipe.feed.ready) >= 8:
            pipe.feed.take(8)
        state = pipe.connected, pipe.stream_serial, pipe.pad_epoch
        now = time.monotonic()
        if state != last or now >= due:
            if pipe.stream_active and (last is None or last[1] != pipe.stream_serial):
                # PipeConsumer returns immediately at a valid stream boundary.
                start = pipe.stats.copy()
            report(snapshot(pipe, start))
            last, due = state, now + 2
    report(snapshot(pipe, start))
    return pipe.child.returncode


def observe(exe, mode, stop, publish):
    """A dashboard observer owns a pipe only. It never enters device admission."""
    from win_client import check_client
    dsp = 'game' if mode == 'dsp' else None
    check_client(exe, True, dsp, 'bass')
    with closing(PipeConsumer(.3, triggers=True, dsp=dsp)) as pipe:
        if stop.is_set():
            return
        pipe.child = subprocess.Popen([str(exe)], cwd=exe.parent, env=pipe.environment())

        def report(data):
            publish(phase='observing', observation=data, source=pipe.source,
                    connected=pipe.connected, pressure=pipe.pressure.poll(),
                    pcm=data['accepted'], dsp_packets=data['dsp_packets'],
                    rumble=data['rumble_events'], rejected=data['rejected'])

        code = monitor(pipe, report, stop)
        if not stop.is_set() and (code or not pipe.connected):
            raise RuntimeError('观察连接已结束，请完全退出旧 Moonlight 再试')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['pcm', 'dsp', 'history'])
    mode = parser.parse_args().mode
    exe = Path(__file__).resolve().parent/'Moonlight'/'Moonlight.exe'
    if mode == 'history':
        sessions = 0
        for path in sorted(exe.parent.glob('Moonlight-*.log')):
            with path.open(encoding='utf-8', errors='replace') as lines:
                for row in stream_ends(lines):
                    sessions += 1
                    print(sessions, json.dumps(row))
        if not sessions:
            print('未找到已结束的串流记录')
        return 0
    from win_probe import check_moonlight
    if not exe.is_file():
        raise SystemExit('需要完整的定制 Moonlight 包')
    check_moonlight(exe)
    with closing(PipeConsumer(.3, triggers=True, dsp='game' if mode == 'dsp' else None)) as pipe:
        print(mode, '只观察反馈，不启动震动。退出 Moonlight 结束观察。', flush=True)
        print('请选择 Desktop 或普通游戏，避免 PCM 专用入口约 30 秒后断开。' if mode == 'dsp'
              else '请选择「XHaptics PCM 游玩」。', flush=True)
        pipe.child = subprocess.Popen([str(exe)], cwd=exe.parent, env=pipe.environment())
        return monitor(pipe, lambda data: print(time.strftime('%H:%M:%S'), json.dumps(data), flush=True))


if __name__ == '__main__':
    raise SystemExit(main())
