# SPDX-License-Identifier: GPL-3.0-or-later
"""Windows x64 local PCM client. Only play opens a motor session."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import signal
import subprocess
import time

from duty_guard import DutyGuard
from pcm_output import deliver_pcm, GRIP_PREFILL
from pcm_parameters import GRIP_GAIN, TRIGGER_GAIN, RUMBLE_TRIGGER_MULTIPLIER
from trigger_route import TriggerRouter
from win_hid import admitted, controller, snapshot, current_path, DeviceMissing, DeviceLost
from flydigi.gpa6 import ReplyTimeout
from win_pipe import PipeConsumer
from win_diagnostics import Monitor
from win_processing import processors
from win_hpss import ENGINES, Renderer, PRESETS, DEFAULT_PRESETS


def baseline_file():
    return Path(os.environ['LOCALAPPDATA'])/'Flydigi-XHaptics'/'identity.json'


def check_client(exe, triggers, dsp, engine):
    # Keep the executable buffer out of the long-lived play frame.
    binary = exe.read_bytes() if exe.is_file() else b''
    if engine != 'bass' and (not dsp or b'XHAPTICS_HPSS' not in binary):
        raise ValueError('HPSS 需要 DSP 模式和支持 HPSS 的定制 Moonlight')
    if dsp and b'XHAPTICS_AUDIO_DSP' not in binary:
        raise ValueError('请使用支持 DSP 的定制 Moonlight')
    if triggers and b'XHAPTICS_TRIGGER_PRESSURE' not in binary:
        raise ValueError('此 Moonlight 未集成扳机行程反馈')
    if b'XHAPTICS_PIPE_SERVER' not in binary:
        raise ValueError('缺少带 Windows 反馈出口的 Moonlight.exe，请先构建定制版')


def play(exe, gain, triggers, trigger_gain, transfer, *, stop=None, publish=None, dsp=None, mix='off', precise=False,
         reconnect=None, engine='bass', presets=None, options=None, seconds=None):
    check_client(exe, triggers, dsp, engine)
    path = baseline_file()
    if not path.exists():
        raise ValueError('请先建立本机基线')
    baseline = json.loads(path.read_text(encoding='utf-8'))
    quitting = False

    def request_stop(*_):
        nonlocal quitting
        quitting = True

    if stop is None:
        signal.signal(signal.SIGINT, request_stop)
        signal.signal(signal.SIGBREAK, request_stop)
    elif stop.is_set():
        return
    with closing(PipeConsumer(gain, triggers, dsp, mix, options=options)) as pipe:
        if engine != 'bass':
            voice = options['voice_profile'] if options and options.get('voice_vad') else None
            pipe.renderer = Renderer(engine, presets=presets, voice=voice)
        if not precise:
            pipe.poll_until = None
        child = subprocess.Popen([str(exe)], env=pipe.environment(), cwd=exe.parent)
        pipe.child = child

        def cancelled():
            return quitting or (stop is not None and stop.is_set())

        if dsp:
            print('DSP 请选择 Desktop 或普通游戏。PCM 专用入口可能在约 30 秒后自动断开。', flush=True)
        print('等待 Moonlight 反馈。按 Ctrl+C 停止震动。', flush=True)
        try:
            supervise(pipe, baseline, triggers, trigger_gain, transfer,
                      lambda: cancelled() or child.poll() is not None, publish, reconnect, options, seconds)
        except BrokenPipeError as exc:
            # The process may still be finishing Qt shutdown after closing
            # its pipe. Device cleanup has already run at this point.
            if not cancelled():
                try:
                    child.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    raise RuntimeError('Moonlight 反馈管道已断开，请退出客户端后重新启动') from exc
        if not cancelled() and child.returncode not in (None, 0):
            raise RuntimeError(f'Moonlight 异常退出（退出码 {child.returncode}），请重新启动')
        if not cancelled() and not pipe.connected:
            raise RuntimeError('Moonlight 未连接反馈管道。请完全退出已有客户端后再试。')


def supervise(pipe, baseline, triggers, trigger_gain, transfer, cancelled, publish=None, reconnect=None,
              options=None, seconds=None):
    """Keep one client and pipe, but never reuse a controller admission."""
    phase, device = 'waiting', '正在检测'
    next_update = next_scan = 0.0
    totals = {'reports_sent': 0, 'nonzero_reports': 0}
    result = {}
    duty = DutyGuard()
    failures = 0
    sessions = 0
    monitor = Monitor() if publish else None
    options = options or {}
    end = None

    def report():
        nonlocal next_update
        if not publish:
            return
        next_update = time.perf_counter() + .5
        dsp = getattr(pipe, 'dsp', None)
        snapshot = monitor.sample(pipe, phase, result, totals)
        publish(diagnostic=snapshot, dsp_status=dsp.mapping_stats() if dsp else None,
                phase=phase, device=device, source=pipe.source, connected=pipe.connected,
                pcm=pipe.stats['accepted'], dsp_packets=pipe.stats.get('dsp_packets', 0),
                rumble=snapshot['rumble'], rejected=snapshot['rejected'], reconnects=max(0, sessions-1),
                reports=snapshot['reports'], nonzero=snapshot['nonzero'],
                pressure=pipe.pressure.poll() if pipe.pressure and phase == 'active' else None)

    def stopped():
        if cancelled() or (end is not None and time.perf_counter() >= end):
            return True
        if publish and time.perf_counter() >= next_update:
            report()
        return False

    def transition(new_phase, label):
        nonlocal phase, device, next_update
        if (phase, device) != (new_phase, label):
            phase, device, next_update = new_phase, label, 0.0
            print(label, flush=True)

    while not stopped():
        try:
            if getattr(pipe, 'stream_active', None) is False:
                transition('stream_idle', '已释放手柄')
                pipe.poll(.02)
                next_scan = 0
                continue
            if getattr(pipe, 'pad_instance', None) == -1:
                transition('pad_idle', '等待手柄唤醒')
                pipe.poll(.02)
                next_scan = 0
                continue
            # Enumerate only while idle. Running sessions detect loss on HID writes.
            if time.perf_counter() >= next_scan:
                current_path()
                next_scan = time.perf_counter() + 1
                transition('waiting', '已检测到手柄')
            if len(pipe.feed.ready) < GRIP_PREFILL:
                pipe.poll(.01)
                continue
            transition('checking', '正在核对设备')
            if stopped():
                return
            result = {'pcm_continuous': True, 'cleanup_errors': []}
            serial = getattr(pipe, 'stream_serial', None)
            epoch = getattr(pipe, 'pad_epoch', 0)

            def session_changed():
                return (serial != getattr(pipe, 'stream_serial', None)
                        or epoch != getattr(pipe, 'pad_epoch', 0)
                        or (reconnect is not None and reconnect.is_set()))

            if reconnect is not None:
                reconnect.clear()
            with controller() as ctrl, admitted(ctrl, baseline, result, triggers) as session:
                if stopped():
                    return
                pipe.discard_pending()
                if session_changed():
                    next_scan = 0
                    continue
                transition('prefill', '身份已验证')
                deadline = time.perf_counter() + 1
                while (len(pipe.feed.ready) < GRIP_PREFILL and not session_changed()
                       and not stopped() and time.perf_counter() < deadline):
                    pipe.poll(.005)
                if stopped():
                    return
                if session_changed() or len(pipe.feed.ready) < GRIP_PREFILL:
                    # Do not keep a verified handle indefinitely across silent gaps.
                    next_scan = 0
                    continue
                processing = processors(options, pipe.pressure if triggers else None)
                if seconds is not None and end is None:
                    end = time.perf_counter() + seconds
                if stopped():
                    return
                with session.output():
                    sessions += 1
                    transition('active', '八爪鱼 6 Pro · 已连接')
                    def send_frame(frame):
                        started = time.perf_counter()
                        session.send(frame)
                        elapsed = (time.perf_counter() - started) * 1000
                        result['max_send_ms'] = max(result.get('max_send_ms', 0.), elapsed)

                    try:
                        deliver_pcm(pipe, 0, lambda: session_changed() or stopped(), result, emit=send_frame, duty=duty,
                                    pressure=pipe.pressure, trigger_enabled=triggers, trigger_mode=options.get('route', 'stereo'),
                                    trigger_gain=trigger_gain, trigger_router=TriggerRouter() if triggers else None,
                                    rumble_trigger_multiplier=transfer, dsp_feed=getattr(pipe, 'dsp', None), **processing)
                    finally:
                        report()
            if result['cleanup_errors']:
                raise RuntimeError('停止清理异常，请检查手柄连接')
            if result.get('stop_reason') == 'scheduler_late':
                raise RuntimeError('输出调度超时，已停止震动')
            if seconds is not None and end is not None:
                return
            if session_changed() and not cancelled():
                if reconnect is not None and reconnect.is_set():
                    reconnect.clear()
                    pipe.discard_pending()
                for key in totals:
                    totals[key] += result.get(key, 0)
                result = {}
                failures = 0
                next_scan = 0
                continue
            return
        except (DeviceMissing, DeviceLost, ReplyTimeout) as exc:
            if result.get('stop_reason') == 'scheduler_late':
                raise RuntimeError('输出调度超时，已停止震动') from exc
            if cancelled():
                return
            if end is not None:
                raise RuntimeError('设备连接中断，短时测试已结束') from exc
            for key in totals:
                totals[key] += result.get(key, 0)
            if result.get('reports_sent', 0) >= 125:
                failures = 0
            result = {}
            failures += 1
            missing = isinstance(exc, DeviceMissing)
            label = '未连接' if missing else '等待手柄就绪' if isinstance(exc, ReplyTimeout) else str(exc)
            transition('recovering' if sessions else 'no_device', label)
            # Drain even while unplugged so the nonblocking client cannot build
            # up a stale backlog. A fresh admission discards these samples again.
            retry = .75 if missing else min(3, .5 * 2 ** min(failures-1, 3))
            until = time.perf_counter() + retry
            while not stopped() and time.perf_counter() < until:
                pipe.poll(.02)
            next_scan = 0
        finally:
            if result.get('reports_sent') and (cancelled() or result.get('stop_reason')):
                print('输出帧', totals['reports_sent'] + result['reports_sent'],
                      'PCM 包', pipe.stats['accepted'], '普通震动', pipe.stats.get('rumble_events', 0))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['check', 'baseline', 'play', 'selftest'])
    parser.add_argument('--moonlight', type=Path, default=Path(__file__).parent/'Moonlight'/'Moonlight.exe')
    parser.add_argument('--gain', type=float, default=GRIP_GAIN.default)
    parser.add_argument('--triggers', action='store_true', help='按扳机行程联动左右震动')
    parser.add_argument('--trigger-gain', type=float, default=TRIGGER_GAIN.default)
    parser.add_argument('--transfer', type=float, default=RUMBLE_TRIGGER_MULTIPLIER.default)
    from dsp_content import MODES
    from win_dsp import MIXES
    parser.add_argument('--precise', action='store_true', help='启用高精度调度')
    parser.add_argument('--engine', choices=ENGINES, default='bass')
    for group, choices in PRESETS.items():
        parser.add_argument('--'+group.replace('_', '-'), default=DEFAULT_PRESETS[group], choices=choices)
    parser.add_argument('--dsp', choices=MODES)
    parser.add_argument('--mix', choices=MIXES, default='off')
    args = parser.parse_args()
    if args.mode == 'selftest':
        from win_probe import check
        check()
    elif args.mode == 'play':
        play(args.moonlight.resolve(), GRIP_GAIN.validate(args.gain), args.triggers,
             TRIGGER_GAIN.validate(args.trigger_gain), RUMBLE_TRIGGER_MULTIPLIER.validate(args.transfer), dsp=args.dsp, mix=args.mix, precise=args.precise, engine=args.engine,
             presets={k: getattr(args, k) for k in PRESETS})
    else:
        with controller() as ctrl:
            data = snapshot(ctrl)
            print('已识别联名版八爪鱼 6 Pro，连接方式', data['info']['connect_type'])
            if args.mode == 'baseline':
                path = baseline_file()
                with path.open('x', encoding='utf-8') as file:
                    json.dump(data, file)
                print('已保存本机基线', path)


if __name__ == '__main__':
    try:
        main()
    except FileExistsError:
        raise SystemExit('已存在设备基线。如需更换设备，请先备份并移走 ' + str(baseline_file()))
    except (OSError, ValueError, RuntimeError, ImportError, KeyError) as error:
        raise SystemExit(str(error))
