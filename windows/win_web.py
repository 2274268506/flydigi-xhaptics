# SPDX-License-Identifier: GPL-3.0-or-later
"""Loopback-only Windows dashboard. One owner thread per device operation."""
import argparse
import re
import time
from collections import deque
from contextlib import contextmanager, ExitStack, redirect_stdout
import json
import os
from pathlib import Path
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from controller_selection import identity_comparison
from dsp_content import MODES
from win_dsp import MIXES
from win_hpss import ENGINES, DEFAULT_PRESETS, inventory, profile_paths, validate_presets
from pcm_parameters import GRIP_GAIN, TRIGGER_GAIN, RUMBLE_TRIGGER_MULTIPLIER
from win_client import baseline_file, controller, play, snapshot
from win_processing import TUNING, validate_tuning
from win_observe import observe

ROOT = Path(__file__).resolve().parent
EXE = ROOT/'Moonlight'/'Moonlight.exe'
OPTIONS = {'gain': GRIP_GAIN, 'trigger_gain': TRIGGER_GAIN, 'transfer': RUMBLE_TRIGGER_MULTIPLIER}
PCM_DEFAULTS = dict(triggers=False, **{k: v.default for k, v in OPTIONS.items()})
DEFAULTS = dict(PCM_DEFAULTS, precise=False, mode='pcm', tuning=TUNING,
                dsp=dict(PCM_DEFAULTS, content='game', mix='off', engine='bass', presets=DEFAULT_PRESETS))


def levels(values):
    if type(values['triggers']) is not bool:
        raise ValueError('请检查扳机联动设置')
    return dict(triggers=values['triggers'], **{k: v.validate(values[k]) for k, v in OPTIONS.items()})


def validated(values):
    if type(values) is dict and values.keys() == PCM_DEFAULTS.keys():
        values = dict(DEFAULTS, **values)
    if type(values) is dict and 'tuning' not in values:
        values = dict(values, tuning=TUNING)
    if type(values) is dict and values.keys() == DEFAULTS.keys() - {'precise'}:
        values = dict(values, precise=False)
    if type(values) is dict and type(values.get('dsp')) is dict:
        audio = dict(values['dsp'])
        audio.setdefault('engine', 'bass')
        audio.setdefault('presets', DEFAULT_PRESETS)
        values = dict(values, dsp=audio)
    if (type(values) is not dict or values.keys() != DEFAULTS.keys()
            or type(values['precise']) is not bool or values['mode'] not in ('pcm', 'dsp') or type(values['dsp']) is not dict
            or values['dsp'].keys() != DEFAULTS['dsp'].keys()
            or values['dsp']['engine'] not in ENGINES
            or values['dsp']['content'] not in MODES or values['dsp']['mix'] not in MIXES):
        raise ValueError('请检查震动设置')
    audio = values['dsp']
    tuning = validate_tuning(values['tuning'])
    if audio['engine'] == 'bass' and tuning['dsp']['voice_vad']:
        raise ValueError('人声检测需要 HPSS 全频音频')
    if not tuning['pressure_linked'] and (values['triggers'] or audio['triggers']):
        raise ValueError('请先开启 LT / RT 压力联动')
    return dict(levels(values), precise=values['precise'], mode=values['mode'], tuning=tuning,
                dsp=dict(levels(audio), content=audio['content'], mix=audio['mix'], engine=audio['engine'],
                         presets=validate_presets(audio['presets'])))


def playback_settings(values):
    timing = {'precise': True} if values['precise'] else {}
    mode = values['mode']
    tuning = values['tuning']
    if tuning[mode] != TUNING[mode] or tuning['shaping'] != 'hard':
        timing['options'] = dict(tuning[mode], shaping=tuning['shaping'])
    if values['mode'] == 'pcm':
        return dict(levels(values), **timing)
    audio = values['dsp']
    output = levels(audio)
    opts = tuning['dsp']
    if not opts['trigger_output'] and (audio['mix'] == 'off' or not opts['rumble_trigger']):
        output['triggers'] = False
    return dict(output, dsp=audio['content'], mix=audio['mix'], engine=audio['engine'],
                presets=audio['presets'], **timing)


def check_playback_settings(settings):
    if settings['mode'] != 'dsp':
        return
    audio, opts = settings['dsp'], settings['tuning']['dsp']
    if audio['mix'] == 'off' and not (opts['grip_output'] or
                                      (audio['triggers'] and opts['trigger_output'])):
        raise ValueError('仅音频模式至少需要一个音频输出')
    if audio['engine'] == 'custom':
        missing = [f'{path.parent.name}/{path.name}' for path in profile_paths(audio['presets'])
                   if not path.is_file()]
        if missing:
            raise ValueError('缺少本地 HPSS 预设 ' + '、'.join(missing))


def compare_baseline(saved, current):
    identity = identity_comparison(current['info'], saved['info'])
    same_uuid = current['uid_before'] == saved['uid_before']
    return dict(uuid_matches=same_uuid, identity=identity,
                matches=same_uuid and all(field['matches'] for field in identity.values()),
                saved_config=saved['status_before'], current_config=current['status_before'])


def write_json(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)


def scheme_name(value):
    if (type(value) is not str or not 1 <= len(value.strip()) <= 32
            or not value.isprintable()):
        raise ValueError('方案名应为 1 到 32 个可显示字符')
    return value.strip()


class Dashboard:
    def __init__(self):
        self.settings = baseline_file().with_name('windows-pcm.json')
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.reconnect = threading.Event()
        self.thread = None
        self.closed = False
        self.last_sample = None
        self.history = deque(maxlen=20)
        self.state = dict(tray=False, phase='idle', task=None, message='', device='未检查', settings=DEFAULTS,
                          live_observer=False, baseline_diff=None)
        if self.settings.exists():
            try:
                self.state['settings'] = validated(json.loads(self.settings.read_text(encoding='utf-8')))
            except (ValueError, OSError):
                self.state['message'] = '设置读取失败，已使用默认值。请重新保存。'

        self.library = self.settings.with_name('windows-schemes.json')
        self.schemes = {}
        self.library_error = ''
        if self.library.exists():
            try:
                items = json.loads(self.library.read_text(encoding='utf-8'))
                if type(items) is not dict or any(scheme_name(k) != k for k in items):
                    raise ValueError('方案格式错误')
                self.schemes = {k: validated(v) for k, v in items.items()}
            except (ValueError, OSError, RecursionError):
                self.library_error = '方案库读取失败，原文件已保留。请检查 windows-schemes.json。'

    def manage_scheme(self, action, values):
        if self.library_error:
            raise ValueError(self.library_error)
        if type(values) is not dict:
            raise ValueError('无效方案')
        name = scheme_name(values.get('name'))
        items = self.schemes.copy()
        if action in ('scheme_apply', 'scheme_delete', 'scheme_update') and name not in items:
            raise ValueError('方案不存在，请重新选择')
        if action == 'scheme_apply':
            write_json(self.settings, items[name])
            self.state.update(phase='idle', settings=items[name], message=f'已应用「{name}」')
            return
        if action == 'scheme_delete':
            del items[name]
            message = f'已删除「{name}」，当前设置保留'
        else:
            if (values.keys() != {'format', 'name', 'settings'}
                    or values['format'] != 'xhaptics-windows-v1'):
                raise ValueError('不支持的方案格式')
            if action != 'scheme_update' and name in items:
                raise ValueError('同名方案已存在，请使用其他名称')
            items[name] = validated(values['settings'])
            message = f'已保存方案「{name}」'
        write_json(self.library, items)
        self.schemes = items
        self.state.update(phase='idle', message=message)

    def status(self):
        catalog = inventory()
        with self.lock:
            matches = [name for name, v in self.schemes.items() if v == self.state['settings']]
            stale = (self.state['task'] in ('play', 'test') and self.last_sample is not None
                     and time.monotonic() - self.last_sample > 3)
            return dict(self.state, diagnostic_stale=stale, schemes=list(self.schemes), matches=matches, library_error=self.library_error,
                        catalog=catalog, baseline=baseline_file().is_file(), client=EXE.is_file(),
                        history=list(self.history))

    def publish(self, **changes):
        with self.lock:
            if 'diagnostic' in changes:
                self.last_sample = time.monotonic()
            if not self.stop.is_set():
                self.state.update(changes)
            elif 'diagnostic' in changes:
                self.state.update({k: changes[k] for k in ('diagnostic','reports','nonzero') if k in changes})

    def action(self, action, values=None):
        with self.lock:
            if self.closed:
                raise ValueError('控制台正在关闭')
            if action == 'live_observer':
                if (type(values) is not bool or self.state['task'] not in ('play', 'test')
                        or self.stop.is_set()):
                    raise ValueError('请在震动会话中开启或关闭实时观察')
                self.state['live_observer'] = values
                return
            if action == 'reconnect':
                if self.state['task'] != 'play' or self.state['phase'] != 'active' or self.stop.is_set():
                    raise ValueError('当前没有运行中的震动')
                self.reconnect.set()
                self.state['phase'] = 'reopening'
                return
            if action == 'stop' and self.state['task'] in ('play', 'observe', 'test'):
                self.stop.set()
                self.state['phase'] = 'stopping'
                return
            if self.state['task']:
                raise ValueError('请等待当前操作结束')
            if action in ('scheme_create', 'scheme_update', 'scheme_apply', 'scheme_delete'):
                return self.manage_scheme(action, values)
            if action == 'validate':
                check_playback_settings(validated(values))
                return
            if action in ('save', 'play', 'test', 'observe'):
                settings = validated(values)
                if action in ('play', 'test') and not baseline_file().is_file():
                    raise ValueError('请先保存设备基线')
                if action in ('play', 'test'):
                    check_playback_settings(settings)
                write_json(self.settings, settings)
                self.state.update(settings=settings, message='设置已保存')
                if action == 'save':
                    self.state['phase'] = 'idle'
                    return
            elif action not in ('check', 'baseline', 'selftest'):
                raise ValueError('无效操作')
            if action in ('play', 'test', 'observe'):
                self.state['observation'] = None
                self.state['diagnostic'] = None
                self.state['last_play'] = None
                self.last_sample = None
            if action in ('play', 'test', 'check', 'baseline'):
                self.state['baseline_diff'] = None
            self.stop.clear()
            self.reconnect.clear()
            self.state.update(task=action, phase='starting', message='', reconnects=0, pcm=0, dsp_status=None, dsp_packets=0, rumble=0,
                              rejected=0, reports=0, nonzero=0, pressure=None, source='waiting', connected=False, live_observer=False)
            self.thread = threading.Thread(target=self.run, args=(action,), daemon=False)
            try:
                self.thread.start()
            except RuntimeError as exc:
                self.thread = None
                self.state.update(task=None, phase='error', message='启动工作线程失败，请重试')
                raise ValueError(self.state['message']) from exc

    def run(self, action):
        started = time.monotonic()
        phase = 'idle'
        try:
            if action == 'observe':
                observe(EXE, self.state['settings']['mode'], self.stop, self.publish)
                message = '观察已结束，切换模式前请退出 Moonlight。'
            elif action in ('play', 'test'):
                settings = self.state['settings']
                kwargs = playback_settings(settings)
                if action == 'test':
                    kwargs['seconds'] = settings['tuning']['seconds']
                play(EXE, **kwargs, stop=self.stop, publish=self.publish, reconnect=self.reconnect)
                message = '震动已停止。再次启动前请退出原 Moonlight。'
            elif action == 'selftest':
                from win_probe import check
                check()
                message = '自检通过，未向手柄输出震动'
            else:
                self.publish(device='检查中')
                with controller() as ctrl:
                    data = snapshot(ctrl)
                    path = baseline_file()
                    if action == 'baseline':
                        with path.open('x', encoding='utf-8') as output:
                            json.dump(data, output)
                        message = '设备基线已保存'
                    elif path.exists():
                        try:
                            saved = json.loads(path.read_text(encoding='utf-8'))
                            diff = compare_baseline(saved, data)
                        except (ValueError, TypeError, KeyError) as exc:
                            raise ValueError('本机基线无法读取，请检查保存的基线文件') from exc
                        self.publish(baseline_diff=diff)
                        if not diff['matches']:
                            phase = 'error'
                            message = '当前手柄身份与基线不符，请连接原手柄并核对连接方式'
                        else:
                            message = '手柄身份与基线一致'
                    else:
                        message = '手柄已识别，可保存本机基线'
                    self.publish(device='八爪鱼 6 Pro · ' + {'wired':'有线', 'dongle':'接收器'}.get(
                        data['info']['connect_type'], '已连接'))
        except Exception as exc:
            phase = 'error'
            message = '已存在基线，不会覆盖' if isinstance(exc, FileExistsError) else str(exc)
            if action in ('check', 'baseline', 'play', 'test'):
                self.publish(device='未确认')
        with self.lock:
            if action in ('play', 'test', 'observe'):
                # Preserve the outcome alongside the sample even after a device check.
                self.state['last_play'] = dict(error=phase == 'error', message=message)
                sample = self.state['observation'] or self.state['diagnostic'] or {}
                self.history.appendleft(dict(
                    task=action, mode=self.state['settings']['mode'], error=phase == 'error',
                    stopped=self.stop.is_set(), seconds=int(time.monotonic() - started),
                    packets=sample.get('session_packets', sample.get('packets')),
                    signal=sample.get('session_nonzero', sample.get('signal')),
                    reports=sample.get('reports'), nonzero=sample.get('nonzero'),
                    diagnosis=sample.get('title'),
                ))
                if phase == 'idle':
                    self.state['device'] = '未检查'
            self.state.update(phase=phase, task=None, message=message, connected=False, pressure=None, live_observer=False)

    def close(self):
        with self.lock:
            self.closed = True
            self.stop.set()
            thread = self.thread
        if thread:
            thread.join()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, data, status=200):
        html = isinstance(data, bytes)
        body = data if html else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', ('text/html' if html else 'application/json') + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get('Host') != self.server.host or self.path != '/':
            return self.reply({}, 404)
        self.reply((ROOT/'dashboard.html').read_bytes())

    def do_POST(self):
        # Closing a Windows socket with unread request bytes can discard the
        # HTTP error response. Consume only bounded bodies, authenticate before
        # parsing or dispatching anything.
        try:
            size = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            size = 0
        body = self.rfile.read(size) if 0 < size <= 8192 else b''
        if (self.headers.get('Host') != self.server.host or self.path != '/api'
                or self.headers.get('Origin') != 'http://' + self.server.host
                or not secrets.compare_digest(self.headers.get('X-Token', '').encode(), self.server.token.encode())):
            return self.reply({}, 403)
        try:
            if not body or len(body) != size or self.headers.get_content_type() != 'application/json':
                raise ValueError('请求格式错误')
            request = json.loads(body)
            if type(request) is not dict:
                raise ValueError('无效请求')
            if request.get('action') != 'status':
                self.server.app.action(request.get('action'), request.get('settings'))
            self.reply(self.server.app.status())
        except (ValueError, OSError, RecursionError) as exc:
            self.reply({'error':str(exc)}, 400)


class Server(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, port=0):
        self.app = Dashboard()
        self.token = secrets.token_urlsafe(32)
        super().__init__(('127.0.0.1', port), Handler)
        self.host = '127.0.0.1:' + str(self.server_port)
        self.url = 'http://' + self.host + '/#' + self.token

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(3)
        return conn, addr

    def server_close(self):
        # Stop output before waiting for any slow HTTP request threads.
        try:
            self.app.close()
        finally:
            super().server_close()


@contextmanager
def dashboard_owner(no_browser):
    """Second launch reopens this user's running dashboard, including during play."""
    if os.name != 'nt':
        yield None
        return
    import msvcrt
    directory = baseline_file().parent
    directory.mkdir(parents=True, exist_ok=True)
    link = directory/'dashboard.url.txt'
    with (directory/'dashboard.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            for _ in range(20):
                try:
                    url = link.read_text(encoding='ascii')
                    if re.fullmatch(r'http://127[.]0[.]0[.]1:[0-9]{1,5}/#[A-Za-z0-9_-]{43}', url):
                        print('控制台已运行', url, flush=True)
                        if not no_browser:
                            os.startfile(url)
                        yield False
                        return
                except FileNotFoundError:
                    pass
                time.sleep(.1)
            raise RuntimeError('控制台已启动，请检查原控制台窗口')
        try:
            yield link
        finally:
            link.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--tray', action='store_true')
    args = parser.parse_args()
    # A detached pythonw process may inherit a stream that fails on write.
    # Keep console-only progress prints out of the entire tray worker lifetime,
    # including shutdown. fallback_console() allocates a real stream if needed.
    with ExitStack() as stack:
        if args.tray and os.name == 'nt':
            stack.enter_context(redirect_stdout(None))
        link = stack.enter_context(dashboard_owner(args.no_browser))
        if link is not False:
            serve(link, args.no_browser, args.tray)


def fallback_console():
    if sys.stdout is not None:
        return
    import ctypes
    if not ctypes.windll.kernel32.AllocConsole():
        raise OSError('托盘和命令行窗口均不可用，请使用 Dashboard.cmd')
    sys.stdout = sys.stderr = open('CONOUT$', 'w', encoding='utf-8', buffering=1)


def run_tray(server, tray):
    worker = threading.Thread(target=server.serve_forever, args=(.1,), name='dashboard-http')
    worker.start()
    try:
        tray.run()
    finally:
        server.app.stop.set()
        server.shutdown()
        worker.join()


def serve(link, no_browser, use_tray=False):
    with Server() as server, ExitStack() as stack:
        tray = None
        if use_tray and os.name == 'nt':
            try:
                from win_tray import Tray, OPEN
                tray = stack.enter_context(Tray(server).installed())
            except (OSError, ImportError, AttributeError):
                fallback_console()
                print('系统托盘不可用，已切换到命令行模式。')
        if link:
            link.write_text(server.url, encoding='ascii')
        if tray is not None:
            server.app.publish(tray=True)
            if not no_browser:
                tray.action(OPEN)
            run_tray(server, tray)
            return
        print('本机控制台', server.url, flush=True)
        print('保持此窗口打开，按 Ctrl+C 停止并退出。', flush=True)
        if not no_browser:
            try:
                os.startfile(server.url)
            except OSError:
                print('请在浏览器打开上方地址。')
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        if os.name != 'nt' or sys.stderr is not None:
            raise
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(exc)+'\n请使用 Dashboard.cmd 查看详细信息。', 'XHaptics', 0x10)
        sys.exit(1)
