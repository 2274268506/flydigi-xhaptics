# SPDX-License-Identifier: GPL-3.0-or-later
"""Cooperative per-user live-output lease; never opens a hardware device."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile


class OutputBusy(ValueError):
    pass


def owner_busy(path=None):
    """Probe the cooperative lease only. Do not create/truncate/stop an owner."""
    path = Path(path) if path is not None else lock_path()
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('输出锁文件无效')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(fd)


def lock_path():
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}')
    if not runtime.is_absolute():
        raise ValueError('XDG_RUNTIME_DIR 必须是绝对路径')
    if not runtime.is_dir():
        runtime = Path(tempfile.gettempdir()) / f'flydigi-xhaptics-{os.getuid()}'
        runtime.mkdir(mode=0o700, exist_ok=True)
    info = runtime.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('输出锁目录必须属于当前用户且不可被其他用户写入')
    return runtime / 'flydigi-xhaptics-output.lock'


@contextmanager
def output_lease(enabled, inherited_fd=None, *, role='live', session_id=None, path=None):
    """The child closes its inherited descriptor, never unlocks the parent's lease.

    An inherited open-file description also keeps the lock held if the parent
    dies before the child finishes cleanup. Unrelated tools/old versions do not
    participate in this cooperative lease.
    """
    if not enabled:
        if inherited_fd is not None:
            raise ValueError('继承输出锁仅能用于显式 --run')
        yield None
        return
    path = Path(path) if path is not None else lock_path()
    owns = inherited_fd is None
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600) if owns else inherited_fd
    try:
        opened, named = os.fstat(fd), path.lstat()
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.getuid() or opened.st_mode & 0o022
                or stat.S_ISLNK(named.st_mode) or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)):
            raise ValueError('输出锁文件或继承描述符无效')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise OutputBusy('已有本项目输出实例正在运行；请先在原终端 Ctrl+C 停止，不能重复启动') from exc
        if owns:
            raw = json.dumps({'pid': os.getpid(), 'role': role, 'session_id': session_id}).encode()
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, raw)
        yield fd
    finally:
        # Do not LOCK_UN: children sharing this description may still be alive.
        # Closing only our fd releases the lease once its last holder exits.
        os.close(fd)
