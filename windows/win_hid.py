# SPDX-License-Identifier: GPL-3.0-or-later
"""Windows HIDAPI adapter for the unnumbered 32-byte GPA6 interface."""
from contextlib import contextmanager
import time
import threading

from readonly_snapshot import ReadOnly
from flydigi import gpa6
from controller_selection import read_identity_ready
from device_output_session import DeviceOutputSession
from grip_probe import planned_frames
from motor_transport import LiveTransport


class DeviceMissing(ValueError):
    """No matching interface yet. Ambiguity is a different, terminal fault."""


class DeviceLost(OSError):
    """HID transport failed. Never reuse this handle."""


def current_path():
    import hid
    try:
        return select_path(hid.enumerate(0x37d7, 0x2502))
    except OSError as exc:
        raise DeviceLost('手柄接口暂不可用') from exc


def select_path(nodes):
    paths = [d['path'] for d in nodes if (d['vendor_id'], d['product_id'],
             d['usage_page'], d['usage']) == (0x37d7, 0x2502, 0xffa0, 1)]
    if not paths:
        raise DeviceMissing('未检测到匹配的手柄，请连接八爪鱼 6 Pro')
    if len(paths) != 1:
        raise ValueError('需要且只能连接一个匹配的 37D7:2502 GPA6 手柄')
    return paths[0]


class Controller:
    report_layout = gpa6.ReportLayout(0, 32)

    def __init__(self, handle):
        self.handle = handle
        self.failed = False
        self.lock = threading.RLock()

    def claim(self):
        return self.lock

    def check_connected(self):
        if self.failed:
            raise DeviceLost('HID 已断开')

    def send(self, report, *, wait, until=None):
        self.check_connected()
        if len(report) != 33 or report[0] != 0:
            raise ValueError('GPA6 report length or ID')
        try:
            if wait:
                for _ in range(64):
                    if not self.handle.read(64, 1):
                        break
                else:
                    raise ValueError('HID input backlog')
            if self.handle.write(bytes(report)) != len(report):
                raise OSError('HID 写入不完整')
            replies = []
            deadline = time.perf_counter() + wait
            while wait and (remaining := deadline - time.perf_counter()) > 0:
                data = bytes(self.handle.read(64, max(1, int(remaining * 1000))))
                if not data:
                    break
                # hidapi normally strips the unnumbered report ID.
                if len(data) == 33 and data[0] == 0:
                    data = data[1:]
                if len(data) != 32:
                    raise ValueError('Invalid GPA6 response length')
                replies.append(data)
                if until and until(replies):
                    break
            return replies
        except OSError as exc:
            self.failed = True
            raise DeviceLost('手柄读写失败') from exc


@contextmanager
def controller():
    import hid
    import msvcrt
    import os
    from pathlib import Path
    directory = Path(os.environ['LOCALAPPDATA'])/'Flydigi-XHaptics'
    directory.mkdir(exist_ok=True)
    with (directory/'device.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        handle = hid.device()
        path = current_path()
        try:
            handle.open_path(path)
        except OSError as exc:
            raise DeviceLost('无法打开手柄，请检查连接或设备占用') from exc
        try:
            yield Controller(handle)
        finally:
            handle.close()


def verify_model(info):
    if (info['device_type'], info['features_raw'], info['firmware'][0]) != (153, 159, 0x9086):
        raise ValueError('仅支持已验证的联名版 SKU 153 / 0x9f / 0x9086')


def snapshot(ctrl):
    protocol = gpa6.Protocol(ReadOnly(ctrl))
    info, uid = read_identity_ready(protocol)
    verify_model(info)
    state = list(protocol.config_state())
    mapping = protocol.read_ram(6)
    gpa6.motor_restore(mapping)
    from controller_selection import identity_matches
    after, uid_after = read_identity_ready(protocol)
    if not identity_matches(info, after) or uid != uid_after or not uid or not int(uid, 16):
        raise ValueError('设备身份不稳定')
    return dict(info=info, uid_before=uid, status_before=state)


@contextmanager
def admitted(ctrl, baseline, result, triggers=False):
    verify_model(baseline['info'])
    # Restore from the current device only, never from an editable profile.
    mapping = gpa6.Protocol(ReadOnly(ctrl)).read_ram(6)
    setup, _, neutral, disable, restores = planned_frames(mapping, 'both', triggers=triggers)
    audit = LiveTransport(ctrl, setup + [neutral] + disable + restores, trace_limit=256)
    session = DeviceOutputSession(ctrl, audit, gpa6.Protocol(audit), baseline,
                                  (setup, neutral, disable, restores), result)
    session.verify()
    if session.before['6'] != mapping:
        raise ValueError('设备设置正在变化，请稍后重试')
    yield session
