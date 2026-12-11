# SPDX-License-Identifier: GPL-3.0-or-later
"""Launch gate for the PCM grip path. Pure checks: no process, socket or device is touched.

A PCM consumer drives the physical grips, so it may start only when the user has
confirmed vibration and the forward socket is a private, user-owned socket path.
"""
import os
import stat
import socket
import errno


class PcmGateError(ValueError):
    pass


def check_pcm_request(request):
    """Return the validated PCM socket path, or raise PcmGateError."""
    if not isinstance(request, dict):
        raise PcmGateError('请求格式无效')
    if request.get('pcm_confirmed') is not True:
        raise PcmGateError('启动 PCM 持续游玩前必须确认手柄将震动')
    socket_path = request.get('pcm_socket')
    if not isinstance(socket_path, str) or not os.path.isabs(socket_path):
        raise PcmGateError('PCM 转发路径必须是绝对路径')
    if len(os.fsencode(socket_path)) >= 108:
        raise PcmGateError('PCM 转发路径过长，超过 Unix socket 上限')
    return socket_path


class SessionGrant:
    """One explicit user grant for automatic PCM starts. Lives in the service process only:
    a restart clears it, and revoking it is immediate."""

    def __init__(self):
        self._granted = False

    def grant(self):
        self._granted = True

    def revoke(self):
        self._granted = False

    @property
    def granted(self):
        return self._granted


def check_socket_ready(socket_path):
    """The consumer must already have bound the socket; the observer only sends to it."""
    parent = os.path.dirname(socket_path)
    try:
        parent_info = os.lstat(parent)
    except OSError as exc:
        raise PcmGateError('PCM 转发目录不存在: ' + str(exc))
    if not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_uid != os.getuid() or parent_info.st_mode & 0o077:
        raise PcmGateError('PCM 转发目录必须是当前用户的 0700 私有目录')
    try:
        info = os.lstat(socket_path)
    except OSError:
        raise PcmGateError('PCM 转发 socket 尚未就绪，请先启动消费者')
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise PcmGateError('PCM 转发路径不是当前用户的 socket')
    return True


def check_forward_directory(socket_path, allow_existing=False):
    """Validate a private reserved path before the managed consumer binds it."""
    if not isinstance(socket_path, str) or not os.path.isabs(socket_path) or len(os.fsencode(socket_path)) >= 108:
        raise PcmGateError('PCM 转发路径必须是短的绝对路径')
    parent = os.path.dirname(socket_path)
    try:
        parent_info = os.lstat(parent)
    except OSError as exc:
        raise PcmGateError('PCM 转发目录不可用: ' + str(exc))
    try:
        info = os.lstat(socket_path)
    except FileNotFoundError:
        info = None
    except OSError as exc:
        raise PcmGateError('PCM 转发目录不可用: ' + str(exc))
    if (not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_uid != os.getuid()
            or parent_info.st_mode & 0o077):
        raise PcmGateError('PCM 转发目录必须是当前用户的 0700 私有目录')
    if info is not None:
        if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid():
            if allow_existing:
                return True
            raise PcmGateError('PCM 地址已被占用或留下残余 socket。请先停止其他输出实例并关闭网页服务；确认没有进程使用后，再删除该 socket 文件并重启服务：' + socket_path)
        raise PcmGateError('PCM 地址存在非预期文件，已拒绝使用；请检查路径：' + socket_path)
    return True


def remove_stale_socket(socket_path):
    """Call only while holding the output lease; preserve live or changed paths."""
    check_forward_directory(socket_path, allow_existing=True)
    try:
        before = os.lstat(socket_path)
    except FileNotFoundError:
        return False
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC)
    try:
        try:
            probe.connect(socket_path)
        except OSError as exc:
            if exc.errno != errno.ECONNREFUSED:
                raise PcmGateError('无法确认 PCM socket 是否空闲：' + str(exc)) from exc
        else:
            raise PcmGateError('PCM socket 正被其他进程使用，请先停止该进程')
    finally:
        probe.close()
    try:
        after = os.lstat(socket_path)
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise PcmGateError('PCM socket 在检查时发生变化，请重试')
        os.unlink(socket_path)
    except FileNotFoundError:
        return False
    return True
