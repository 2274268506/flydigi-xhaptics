# SPDX-License-Identifier: GPL-3.0-or-later
"""Windows settings adapter for the shared Linux PCM and trigger processors."""
from pcm_parameters import GRIP_BOOST
from pcm_grip_map import EnvelopeNormalizer
from trigger_curve import TriggerCurve
from trigger_mode import TriggerModeSelector
from trigger_motor import TriggerMotor
from pressure_mix import START_PCT, FULL_PCT
from vad import VOICE_PROFILES

GATE = dict(response='linear', motor='off', release_ms=150, pulse_ms=150)
TUNING = dict(pressure_linked=True, shaping='hard', seconds=5,
              pcm=dict(GATE, fallback=True, boost=1.0),
              dsp=dict(GATE, grip_output=True, trigger_output=True, rumble_trigger=True, route='stereo',
                       voice_vad=False, voice_profile='balanced'))


def validate_tuning(raw):
    if type(raw) is not dict or raw.keys() != TUNING.keys():
        raise ValueError('请检查处理与保护设置')
    if (type(raw['pressure_linked']) is not bool or raw['shaping'] not in ('hard', 'soft')
            or type(raw['seconds']) is not int or not 1 <= raw['seconds'] <= 30):
        raise ValueError('请检查压力联动、限幅和测试时长')
    result = dict(raw)
    for mode in ('pcm', 'dsp'):
        v = raw[mode]
        if type(v) is not dict or v.keys() != TUNING[mode].keys():
            raise ValueError('无效的输出参数')
        for key, default in TUNING[mode].items():
            if type(default) is bool and type(v[key]) is not bool:
                raise ValueError('输出开关必须是布尔值')
        if (v['response'] not in ('linear', 'auto') or v['motor'] not in ('off', 'hold', 'pulse')
                or any(type(v[k]) is not int or not 0 <= v[k] <= 1000 for k in ('release_ms', 'pulse_ms'))):
            raise ValueError('请检查扳机响应和尾音时长')
        if v['response'] == 'auto' and v['motor'] != 'off':
            raise ValueError('自动识别与保持、脉冲模式不能同时开启')
        result[mode] = dict(v)
    result['pcm']['boost'] = GRIP_BOOST.validate(raw['pcm']['boost'])
    if raw['dsp']['route'] not in ('stereo', 'auto', 'both', 'left', 'right'):
        raise ValueError('无效的扳机左右路由')
    if raw['dsp']['voice_profile'] not in VOICE_PROFILES:
        raise ValueError('无效的人声过滤档位')
    return result


class TravelGate:
    """Discard any tail when SDL pressure expires, including during reconnect."""
    def __init__(self, sensor, options):
        self.sensor = sensor
        self.options = options
        self.processor = None

    def step(self, now_ms, travel_pct):
        if not self.sensor.fresh():
            self.processor = None
            return 0.
        v = self.options
        if v['response'] == 'auto':
            if self.processor is None:
                self.processor = TriggerModeSelector()
            return self.processor.gain(now_ms, round(travel_pct * 255 / 100))
        if self.processor is None:
            curve = TriggerCurve([(START_PCT, 0), ((START_PCT + FULL_PCT)/2, 50), (FULL_PCT, 100)])
            self.processor = TriggerMotor(curve, mode=v['motor'], release_ms=v['release_ms'], pulse_ms=v['pulse_ms'])
        return self.processor.step(now_ms, travel_pct)


def processors(options, pressure):
    args = {}
    if options.get('boost', 1) > 1:
        args['normalizer'] = EnvelopeNormalizer(max_boost=options['boost'])
    if pressure and (options.get('response') == 'auto' or options.get('motor', 'off') != 'off'):
        args['trigger_motors'] = tuple(TravelGate(pressure, options) for _ in range(2))
    return args
