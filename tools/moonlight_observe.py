# SPDX-License-Identifier: GPL-3.0-or-later
"""Prepare a bounded feedback observer and print, never run, the VRR command."""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import tempfile
import sys
import signal
import os
import threading
import time

from moonlight_feedback import observe
from contextlib import nullcontext
from session_record import atomic_json, identifier
from haptic_pcm_record import PcmRecorder
from summarize_observation import summarize

ROOT = Path(__file__).resolve().parents[1]


def saved_observation(path, seconds, player, directory, *, wait_seconds=600, start_fd=None, record_seconds=0,
                      auto_summarize=False, forward_pcm_to=None, ready_file=None, status_file=None):
    directory=Path(directory)
    directory.mkdir(parents=True,exist_ok=False,mode=0o700 if record_seconds else 0o755)
    recorder=PcmRecorder(directory,record_seconds) if record_seconds else None
    from event_log_budget import EventLogBudget
    budget=EventLogBudget(maximum=20*1024*1024,pcm_share=0.8)
    with (directory/'events.jsonl').open('w',encoding='utf-8') as log:
        def record(event):
            line=budget.admit(event)
            if line is not None:
                log.write(line);log.flush()
                return True
            return False
        atomic_json(directory/'summary.json',{'status':'waiting','player':player,'seconds':seconds,
                    'wait_seconds':wait_seconds,'record_seconds':record_seconds,
                    'classification':'explicit haptic PCM recording; no game audio or motor output' if recorder else 'statistics-only; no raw PCM/audio/HID output'})
        live_stats={'received':0,'forwarded':0,'forward_dropped':0,'rejected':0,
                    'last_valid_monotonic_ns':None}
        done=threading.Event()
        def publish():
            while not done.is_set():
                try:
                    atomic_json(status_file, {**live_stats, 'sample_monotonic_ns':time.monotonic_ns()})
                except (OSError,ValueError):
                    pass
                if done.wait(1):break
        status_thread=None
        if status_file is not None:
            status_thread=threading.Thread(target=publish,daemon=True)
            status_thread.start()
        try:
            def ready_callback(socket_path):
                if ready_file:
                    temporary_ready = str(ready_file) + '.tmp'
                    fd=os.open(temporary_ready,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_CLOEXEC,0o600)
                    with os.fdopen(fd,'w') as ready:
                        ready.write(socket_path)
                        ready.flush()
                        os.fsync(ready.fileno())
                    os.rename(temporary_ready, ready_file)
            result=observe(path,seconds,player,wait_seconds=wait_seconds,start_fd=start_fd,record=record,
                           pcm_recorder=recorder,forward_pcm_to=forward_pcm_to,ready_callback=ready_callback,
                           live_stats=live_stats if status_file is not None else None)
        except Exception as exc:
            live_stats.update(phase='finished',stop_reason='error',error=str(exc)[:1024])
            atomic_json(directory/'summary.json',{'status':'error','error':str(exc),
                        'events_log_bytes':budget.written,'events_log_count':budget.events_written,'events_log_omitted':budget.omitted,'events_omitted_by_kind':budget.omitted_by_kind})
            raise
        finally:
            done.set()
            if status_thread is not None:status_thread.join(timeout=2)
            if status_file is not None:
                try:
                    atomic_json(status_file, {**live_stats, 'forward_failures':dict(live_stats.get('forward_failures', {})),
                                              'sample_monotonic_ns':time.monotonic_ns()})
                except (OSError,ValueError):
                    pass
            if recorder is not None:recorder.close()
        result.update(status='finished',events_log_bytes=budget.written,events_log_count=budget.events_written,events_log_omitted=budget.omitted,events_omitted_by_kind=budget.omitted_by_kind)
        atomic_json(directory/'summary.json',result)
        if auto_summarize:
            verdict = summarize(directory)
            atomic_json(directory/'verdict.json',verdict)
            result['verdict'] = verdict['verdict']
        return result


def checked_client(binary, manifest, pcm=False, recording=False, diagnostics=False):
    record = json.loads(Path(manifest).read_text())
    if record.get('observation_guards') is not True:
        raise ValueError('build record does not attest observation guards')
    if pcm and record.get('pcm_observation_capability') is not True:
        raise ValueError('build record does not attest statistics-only PCM capability')
    if recording and record.get('pcm_recording_capability') is not True:
        raise ValueError('build record does not attest bounded PCM recording capability')
    if diagnostics and record.get('pcm_diagnostics_capability') is not True:
        raise ValueError('build record does not attest bounded PCM rejection diagnostics')
    actual = hashlib.sha256(Path(binary).read_bytes()).hexdigest()
    if actual != record.get('binary_sha256'):
        raise ValueError('client differs from the verified observation build; rebuild and revalidate first')
    return Path(binary).resolve()


def preflight(binary, manifest, player, pcm=False, record_seconds=0, diagnostics=False):
    """Validate a planned observation without binding a socket or taking a lease.

    Nothing is started: no Moonlight, no observer, no controller, no motor.
    """
    if diagnostics and not pcm:
        raise ValueError('PCM diagnostics requires PCM observation')
    if record_seconds and not pcm:
        raise ValueError('recording requires PCM observation')
    resolved = checked_client(binary, manifest, pcm, bool(record_seconds), diagnostics)
    temp = Path(tempfile.gettempdir())
    if not temp.is_dir():
        raise ValueError('temporary directory is missing')
    # Representative short socket path; the real run creates a fresh random one.
    template_socket = temp / 'xhaptics-observe-PREFLIGHT' / 'feedback.sock'
    if len(str(template_socket).encode()) >= 108:
        raise ValueError('temporary directory path too long for a Unix socket')
    command = client_command(resolved, template_socket, player, pcm, record_seconds, diagnostics)
    caps = ['observe_guards']
    if pcm:
        caps.append('pcm_observation')
    if record_seconds:
        caps.append('pcm_recording')
    if diagnostics:
        caps.append('pcm_diagnostics')
    checklist = [
        'Exit the existing Moonlight/stream cleanly before launching the printed command.',
        'Confirm the physical controller is connected before starting the stream.',
        'Launch ONLY the printed client command (not the desktop icon or the original AppImage).',
        'Start the stream from XHaptics PCM Observer, then press Enter (or trigger feedback) to begin timing.',
        'Do not run Web continuous-play (project motor output) while observing.',
        'Read results with: python3 tools/summarize_observation.py <printed evidence dir>',
    ]
    return {'ok': True, 'scope': 'preflight only: no socket, no lease, no client, no motor',
            'binary': str(resolved), 'binary_sha256': hashlib.sha256(resolved.read_bytes()).hexdigest(),
            'requested_capabilities': caps, 'player': player,
            'record_seconds': record_seconds, 'command_template': command,
            'checklist': checklist}


def direct_client_command(binary, consumer_socket, player):
    """Minimal Moonlight environment for direct PCM to the consumer (no observer).

    OBSERVE_ONLY stays on so only the selected player is exported and the physical
    output comes solely from the consumer. Recording and diagnostics are not added.
    """
    if type(player) is not int or not 0 <= player <= 15:
        raise ValueError('player must be within 0..15')
    return ['env', 'XDG_CONFIG_HOME=' + str(Path.home() / '.config/moonlight-vrr'),
            'XDG_CACHE_HOME=' + str(Path.home() / '.cache/moonlight-vrr'),
            'XHAPTICS_FEEDBACK_SOCKET=' + str(consumer_socket), 'XHAPTICS_FEEDBACK_PLAYER=' + str(player),
            'XHAPTICS_FEEDBACK_OBSERVE_ONLY=1', 'XHAPTICS_FEEDBACK_PCM_OBSERVE=1', str(binary)]


def client_command(binary, socket_path, player, pcm=False, record_seconds=0, diagnostics=False, continuous=False):
    if type(player) is not int or not 0 <= player <= 15:
        raise ValueError('player must be within 0..15')
    command = ['env', 'XDG_CONFIG_HOME=' + str(Path.home() / '.config/moonlight-vrr'),
            'XDG_CACHE_HOME=' + str(Path.home() / '.cache/moonlight-vrr'),
            'XHAPTICS_FEEDBACK_SOCKET=' + str(socket_path), 'XHAPTICS_FEEDBACK_PLAYER=' + str(player),
            'XHAPTICS_FEEDBACK_OBSERVE_ONLY=1']
    if pcm:
        command += ['XHAPTICS_FEEDBACK_PCM_OBSERVE=1']
    if diagnostics:
        if not pcm:raise ValueError('PCM diagnostics requires PCM observation')
        command += ['XHAPTICS_FEEDBACK_PCM_DIAGNOSTICS=1']
    if record_seconds:
        if not pcm or type(record_seconds) is not int or not 1<=record_seconds<=60:
            raise ValueError('recording requires PCM observation and explicit seconds 1..60')
        command += ['XHAPTICS_FEEDBACK_PCM_RECORD_SECONDS='+str(record_seconds)]
    if continuous:
        if not pcm:
            raise ValueError('continuous PCM forwarding requires PCM observation')
        command += ['XHAPTICS_FEEDBACK_PCM_CONTINUOUS=1']
    return command + [str(binary)]


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--prepare', action='store_true', help='Explicitly listen; never launches Moonlight')
    group.add_argument('--preflight', action='store_true',
                       help='Validate a planned run without socket/lease/client/motor')
    parser.add_argument('--player', type=int, default=0, choices=range(16))
    parser.add_argument('--seconds', type=int, default=30, help='Observation seconds; 0 runs until stopped')
    parser.add_argument('--wait-seconds',type=int,default=600,
                        help='Bounded preparation wait before Enter/first valid feedback (default600;0 starts immediately)')
    parser.add_argument('--pcm-observation', action='store_true',
                        help='Explicitly request selected-player statistics-only native PCM capability')
    parser.add_argument('--record-pcm-seconds',type=int,default=0,
                        help='Explicitly record first 1..60 s native actuator PCM; default 0 statistics only')
    parser.add_argument('--forward-pcm',type=Path,default=None,
                        help='Fan validated raw PCM out to this private consumer socket; requires --record-pcm-seconds or --continuous-pcm')
    parser.add_argument('--continuous-pcm',action='store_true',
                        help='Export raw PCM continuously (no bounded window); requires --pcm-observation and --forward-pcm')
    parser.add_argument('--ready-file', type=Path, help='Create this private file only after the observer socket is bound')
    parser.add_argument('--status-file', type=Path, help='Write periodic metadata-only forwarding statistics')
    parser.add_argument('--pcm-diagnostics',action='store_true',
                         help='Bounded metadata-only PCM registration/rejection reasons; requires PCM observation')
    parser.add_argument('--summarize',action='store_true',
                         help='After the run, auto-summarize into verdict.json and print the verdict')
    parser.add_argument('--client', type=Path, default=ROOT/'build/moonlight-vrr-compile/app/moonlight')
    parser.add_argument('--manifest', type=Path,
                        default=ROOT/'evidence/adaptive-export-20261208/build.json')
    args = parser.parse_args()
    limit = 3600 if (args.continuous_pcm and args.forward_pcm is not None) else 120
    if args.prepare and not 0 <= args.seconds <= limit:
        parser.error('--prepare requires seconds 0..%d (0 unlimited)' % limit)
    if not 0<=args.wait_seconds<=600:parser.error('wait-seconds must be within0..600')
    if args.continuous_pcm and (not args.pcm_observation or args.forward_pcm is None or args.record_pcm_seconds):
        parser.error('--continuous-pcm requires --pcm-observation and --forward-pcm, and no --record-pcm-seconds')
    if args.forward_pcm is not None and not (args.record_pcm_seconds or args.continuous_pcm):
        parser.error('--forward-pcm requires --record-pcm-seconds or --continuous-pcm')
    if not 0<=args.record_pcm_seconds<=60 or (args.record_pcm_seconds and not args.pcm_observation):
        parser.error('record-pcm-seconds requires PCM observation and seconds 1..60 (0 disables)')
    if args.pcm_diagnostics and not args.pcm_observation:parser.error('pcm-diagnostics requires pcm-observation')
    binary = args.client.resolve()
    if not binary.is_file():
        parser.error('independent VRR client not built')
    if args.preflight:
        try:
            print(json.dumps(preflight(binary, args.manifest, args.player, args.pcm_observation,
                                       args.record_pcm_seconds, args.pcm_diagnostics), ensure_ascii=False, indent=2))
            return
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    try:
        binary = checked_client(binary, args.manifest, args.pcm_observation, bool(args.record_pcm_seconds),args.pcm_diagnostics)
        if args.continuous_pcm and json.loads(args.manifest.read_text()).get('continuous_pcm_capability') is not True:
            parser.error('--continuous-pcm requires a build record that attests continuous_pcm_capability (see evidence/moonlight-continuous-20261208/build.json)')
        with nullcontext():  # feedback observation never drives output; the run owns the lease
            with tempfile.TemporaryDirectory(prefix='xhaptics-observe-') as directory:
                socket_path = Path(directory)/'feedback.sock'
                evidence=ROOT/'evidence'/identifier('pcm-observation')
                print('结果自动保存：'+str(evidence),flush=True)
                print('仅反馈观察：不会自动启动 Moonlight、采集音频或驱动马达。', flush=True)
                print('观察器就绪后，在另一终端显式运行以下独立客户端命令：', flush=True)
                print(shlex.join(client_command(binary, socket_path, args.player, args.pcm_observation,
                    args.record_pcm_seconds,args.pcm_diagnostics,continuous=args.continuous_pcm)), flush=True)
                if args.pcm_diagnostics:
                    print('PCM诊断已开启：每种原因最多4条，只记录元数据；注册/拒绝诊断不会自动开始观察计时。',flush=True)
                if args.record_pcm_seconds:
                    print('已显式开启原生触觉PCM记录：从客户端首个有效PCM回调开始，最多'+str(args.record_pcm_seconds)+'秒；不是麦克风或游戏混音录音。到达客户端或接收上限后不自动重录。',flush=True)
                if args.pcm_observation:
                    print('PCM仅统计接收：请求能力不代表主机已创建DualSense音频设备，也不代表游戏输出了非零触觉。',flush=True)
                print('先连接手柄，再手动打开上述客户端并开始串流。回到本终端按回车开始计时；收到首条有效反馈也会自动开始。',flush=True)
                print('准备阶段最长'+str(args.wait_seconds)+'秒，不占用'+str(args.seconds)+'秒观察时长。超时后旧socket失效，不要重复使用旧命令。',flush=True)
                start_fd=sys.stdin.fileno() if sys.stdin.isatty() else None
                old=signal.getsignal(signal.SIGTERM)
                def stop(*_):raise KeyboardInterrupt
                signal.signal(signal.SIGTERM,stop)
                try:
                    final=saved_observation(socket_path,args.seconds,args.player,evidence,
                        wait_seconds=args.wait_seconds,start_fd=start_fd,record_seconds=args.record_pcm_seconds,
                        auto_summarize=args.summarize,forward_pcm_to=args.forward_pcm,ready_file=args.ready_file,
                        status_file=args.status_file)
                    print(json.dumps(final),flush=True)
                    if args.summarize:
                        print('结论: '+str(final.get('verdict'))+'  —— 详见 '+str(evidence/'verdict.json'),flush=True)
                finally:signal.signal(signal.SIGTERM,old)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
