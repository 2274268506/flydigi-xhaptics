# SPDX-License-Identifier: GPL-3.0-or-later
"""Session-only health snapshots. Never retain audio, packet bodies or identifiers."""
from collections import deque
import time

SOURCES = {'pcm': '原生 PCM', 'rumble': '普通震动', 'dsp': 'DSP 音频', 'dsp_mix': 'DSP 混合'}
PHASES = {'waiting': '等待反馈', 'checking': '核对设备', 'prefill': '等待新数据',
          'no_device': '未检测到手柄', 'recovering': '正在重连手柄', 'pad_idle': '等待手柄唤醒',
          'stream_idle': '串流已结束', 'active': '震动运行中'}


def diagnose(phase, connected, source, audio, mix, delta, timeout):
    if timeout:
        return '调度超时', '本机输出延误超过 24 ms，已停止。请检查系统负载后重新启动。'
    if phase in ('no_device', 'recovering', 'pad_idle'):
        return PHASES[phase], '请检查连接或唤醒手柄，程序会自动重新核对设备。'
    if phase == 'stream_idle':
        return PHASES[phase], '已释放手柄。在同一 Moonlight 窗口重新连接即可恢复。'
    if phase == 'checking':
        return PHASES[phase], '正在核对设备身份，尚未开始震动。'
    if not connected:
        return '等待 Moonlight', '反馈管道尚未连接。请从控制台启动定制版并进入串流。'
    if phase == 'active' and delta.get('reports') == 0:
        return '未写入输出帧', '本次采样期间未完成手柄写入，请检查设备状态。'
    if source == 'rumble':
        if audio:
            return '仅普通震动', '目前没有可用的 DSP 音频。请检查串流声音是否开启。'
        return '普通震动回退', '当前没有有效 PCM，正在使用普通震动。游戏可能只支持普通震动。'
    if source not in SOURCES:
        if delta.get('rejected'):
            return '反馈被拒收', '请检查下方拒收原因，并确认使用同一版本附带的 Moonlight。'
        if audio and mix == 'off' and delta.get('rumble'):
            return '仅收到普通震动事件', '当前选择了仅音频。请开启串流声音或启用普通震动混合。'
        if audio and delta.get('packets'):
            return '等待音频处理', '已经收到音频包，正在等待渲染结果。'
        if audio:
            return '没有 DSP 音频', '请确认串流已开始，且 Moonlight 开启了声音。'
        return '没有震动反馈', '请在游戏中触发震动。原生 PCM 需选择「XHaptics PCM 游玩」并使用支持的游戏。'
    if phase != 'active':
        return '等待输出准备', '已有反馈，正在等待新样本填满启动缓冲。'
    if delta.get('nonzero'):
        return '已写入非零帧', '程序已向手柄发送震动。如无震感，请在控制页点击「重连手柄」。'
    if delta.get('packets') and not delta.get('signal') and source != 'dsp_mix':
        return '输入为静音' if audio else 'PCM 数据全零', '本次采样收到的信号全为零。请在有动作或音效的场景再次观察。'
    if delta.get('reports'):
        return '输出为零', '已写入静音帧。请检查增益、音频内容、预设和扳机联动条件。'
    return '正在采样', '等待下一个采样周期。'


class Monitor:
    def __init__(self):
        self.start = time.perf_counter()
        self.previous = None
        self.peak = 0.
        self.send_peak = 0.
        self.events = deque(maxlen=20)
        self.last_event = None

    def sample(self, pipe, phase, result, totals):
        now = time.perf_counter()
        stats = pipe.stats
        dsp = getattr(pipe, 'dsp', None)
        audio = dsp is not None
        counts = dict(packets=stats.get('dsp_packets' if audio else 'accepted', 0),
                      signal=stats.get('dsp_signal' if audio else 'nonzero_packets', 0),
                      rejected=stats['rejected'], rumble=stats.get('rumble_events', 0),
                      reports=totals['reports_sent'] + result.get('reports_sent', 0),
                      nonzero=totals['nonzero_reports'] + result.get('nonzero_reports', 0))
        delta, rate = {}, None
        if self.previous:
            last, old, old_phase = self.previous
            if now-last >= .25 and old_phase == phase:
                delta = {k: v-old[k] for k, v in counts.items()}
                if phase == 'active':
                    rate = round(delta['reports']/(now-last), 1)
        self.previous = now, counts, phase
        self.peak = max(self.peak, result.get('max_host_lateness_ms', 0))
        self.send_peak = max(self.send_peak, result.get('max_send_ms', 0))
        timeout = result.get('stop_reason') == 'scheduler_late'
        title, hint = diagnose(phase, pipe.connected, pipe.source, audio,
                               getattr(dsp, 'mix', None), delta, timeout)
        event = '调度超时' if timeout else PHASES.get(phase, phase)
        if phase == 'active' and not timeout:
            event += ' · ' + SOURCES.get(pipe.source, '等待反馈')
        elapsed = int(now-self.start)
        if event != self.last_event:
            self.last_event = event
            self.events.appendleft((elapsed, event))
        return dict(title=title, hint=hint, elapsed=elapsed, audio=audio, connected=pipe.connected,
                    source=SOURCES.get(pipe.source, '等待反馈'), rate=rate, peak=round(self.peak, 2),
                    send_peak=round(self.send_peak, 2), buffer=len(dsp.stamps if audio else pipe.feed.ready),
                    underruns=getattr(pipe.feed, 'underruns', 0),
                    reasons=dict(stats.get('reject_reasons', {})), events=list(self.events), **counts)
