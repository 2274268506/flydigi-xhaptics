# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Windows tray. The UI thread never performs device I/O."""
import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager
import os

OPEN, STOP, EXIT = 1, 2, 3
WM_CLOSE, WM_TIMER = 0x10, 0x113
CALLBACK = 0x8001
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
LRESULT = c.c_ssize_t
WNDPROC = c.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WindowClass(c.Structure):
    _fields_ = [('style', w.UINT), ('proc', WNDPROC), ('classExtra', c.c_int),
                ('windowExtra', c.c_int), ('instance', w.HINSTANCE), ('icon', w.HICON),
                ('cursor', w.HANDLE), ('background', w.HBRUSH), ('menu', w.LPCWSTR),
                ('name', w.LPCWSTR)]


class IconData(c.Structure):
    _fields_ = [('size', w.DWORD), ('window', w.HWND), ('id', w.UINT),
                ('flags', w.UINT), ('callback', w.UINT), ('icon', w.HICON),
                ('tip', c.c_wchar*128), ('state', w.DWORD), ('mask', w.DWORD),
                ('info', c.c_wchar*256), ('version', w.UINT), ('title', c.c_wchar*64),
                ('infoFlags', w.DWORD), ('guid', c.c_byte*16), ('balloon', w.HICON)]


def bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = args, result
    return fn


user = c.WinDLL('user32', use_last_error=True)
module = bind(c.WinDLL('kernel32', use_last_error=True), 'GetModuleHandleW', w.HMODULE, w.LPCWSTR)
register = bind(user, 'RegisterClassW', w.ATOM, c.POINTER(WindowClass))
unregister = bind(user, 'UnregisterClassW', w.BOOL, w.LPCWSTR, w.HINSTANCE)
create = bind(user, 'CreateWindowExW', w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
              c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
destroy = bind(user, 'DestroyWindow', w.BOOL, w.HWND)
default_proc = bind(user, 'DefWindowProcW', LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
post = bind(user, 'PostMessageW', w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
get_message = bind(user, 'GetMessageW', c.c_int, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
dispatch = bind(user, 'DispatchMessageW', LRESULT, c.POINTER(w.MSG))
timer = bind(user, 'SetTimer', c.c_size_t, w.HWND, c.c_size_t, w.UINT, w.LPVOID)
menu_new = bind(user, 'CreatePopupMenu', w.HMENU)
append = bind(user, 'AppendMenuW', w.BOOL, w.HMENU, w.UINT, c.c_size_t, w.LPCWSTR)
menu_free = bind(user, 'DestroyMenu', w.BOOL, w.HMENU)
track = bind(user, 'TrackPopupMenu', w.UINT, w.HMENU, w.UINT, c.c_int, c.c_int, c.c_int, w.HWND, w.LPVOID)
foreground = bind(user, 'SetForegroundWindow', w.BOOL, w.HWND)
icon_new = bind(user, 'CreateIcon', w.HICON, w.HINSTANCE, c.c_int, c.c_int, c.c_ubyte,
                c.c_ubyte, w.LPVOID, w.LPVOID)
icon_free = bind(user, 'DestroyIcon', w.BOOL, w.HICON)
notify = bind(c.WinDLL('shell32', use_last_error=True), 'Shell_NotifyIconW', w.BOOL,
              w.DWORD, c.POINTER(IconData))


def make_icon(instance):
    pixels = (c.c_uint32 * 1024)()
    for y in range(32):
        for x in range(32):
            if max(0, abs(x-15.5)-9)**2 + max(0, abs(y-15.5)-9)**2 <= 42:
                pulse = any(abs(x-pos) <= 1 and abs(y-15.5) < height
                            for pos, height in ((6, 3), (11, 8), (16, 12), (21, 7), (26, 3)))
                pixels[y*32+x] = 0xff70ebc6 if pulse else 0xff162830
    return icon_new(instance, 32, 32, 1, 32, (c.c_ubyte*128)(), pixels)


class Tray:
    def __init__(self, server):
        self.server = server
        self.restart = user.RegisterWindowMessageW('TaskbarCreated')
        self.window = None
        self.visible = False
        self.done = False
        self.icon = IconData()
        self.icon.size = c.sizeof(IconData)
        self.icon.flags = 7  # NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.icon.id, self.icon.callback = 1, CALLBACK

    def status(self):
        app = self.server.app
        with app.lock:
            task, phase = app.state['task'], app.state['phase']
            mode = app.state['settings']['mode'].upper()
        if task == 'observe':
            text = '只读观察中'
        elif task in ('play', 'test'):
            text = {'active':mode+' 震动运行中', 'stopping':'正在停止', 'pad_idle':'等待手柄唤醒',
                    'recovering':'正在重连', 'stream_idle':'等待重新串流',
                    'no_device':'等待手柄'}.get(phase, '等待反馈')
        else:
            text = '正在检查' if task else '请检查控制台' if phase == 'error' else '就绪'
        return 'XHaptics · ' + text, task in ('play', 'test', 'observe') and phase != 'stopping'

    def refresh(self):
        tip, _ = self.status()
        if self.visible and self.icon.tip == tip:
            return
        self.icon.tip = tip
        self.visible = bool(notify(NIM_MODIFY if self.visible else NIM_ADD, c.byref(self.icon)))

    def action(self, command):
        if command == OPEN:
            try:
                os.startfile(self.server.url)
            except OSError:
                user.MessageBoxW(None, '请复制下方地址到浏览器，请勿分享。\n'+self.server.url,
                                 'XHaptics', 0x30)
        elif command == STOP:
            try:
                self.server.app.action('stop')
            except ValueError:
                pass  # Playback can finish while the menu is open.
        elif command == EXIT:
            post(self.window, WM_CLOSE, 0, 0)

    def popup(self):
        menu = menu_new()
        if not menu:
            return
        try:
            tip, playing = self.status()
            append(menu, 1, 0, tip)
            append(menu, 0x800, 0, None)
            append(menu, 0, OPEN, '打开控制台')
            append(menu, 0 if playing else 1, STOP, '停止震动')
            append(menu, 0x800, 0, None)
            append(menu, 0, EXIT, '停止并退出')
            point = w.POINT()
            user.GetCursorPos(c.byref(point))
            foreground(self.window)
            command = track(menu, 0x102, point.x, point.y, 0, self.window, None)
            post(self.window, 0, 0, 0)
        finally:
            menu_free(menu)
        self.action(command)

    def handle(self, hwnd, msg, wp, lp):
        if msg == CALLBACK:
            if lp == 0x203:  # WM_LBUTTONDBLCLK
                self.action(OPEN)
            elif lp == 0x205:  # WM_RBUTTONUP
                self.popup()
        elif msg == WM_CLOSE or (msg == 0x16 and wp):  # WM_ENDSESSION
            self.server.app.stop.set()
            self.done = True
        elif msg == WM_TIMER or (self.restart and msg == self.restart):
            if msg == self.restart:
                self.visible = False
            self.refresh()
        else:
            return default_proc(hwnd, msg, wp, lp)
        return 0

    @contextmanager
    def installed(self):
        instance = module(None)
        name = 'XHapticsTray'+str(os.getpid())
        wc = WindowClass(proc=WNDPROC(self.handle), instance=instance, name=name)
        if not register(c.byref(wc)):
            raise c.WinError(c.get_last_error())
        try:
            self.window = create(0, name, 'XHaptics', 0, 0, 0, 0, 0, None, None, instance, None)
            self.icon.window = self.window
            self.icon.icon = make_icon(instance)
            if not self.window or not self.icon.icon or not timer(self.window, 1, 1000, None):
                raise c.WinError(c.get_last_error())
            self.refresh()
            if not self.visible:
                raise OSError('Windows 任务栏不可用')
            yield self
        finally:
            if self.visible:
                notify(NIM_DELETE, c.byref(self.icon))
            if self.window:
                destroy(self.window)
            if self.icon.icon:
                icon_free(self.icon.icon)
            unregister(name, instance)

    def run(self):
        msg = w.MSG()
        while not self.done:
            code = get_message(c.byref(msg), None, 0, 0)
            if code == -1:
                raise c.WinError(c.get_last_error())
            if code == 0:
                return
            dispatch(c.byref(msg))
