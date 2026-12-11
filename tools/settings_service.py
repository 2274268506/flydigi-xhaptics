# SPDX-License-Identifier: GPL-3.0-or-later
"""Private per-project discovery for reopening this user's settings service.

An authenticated loopback probe is mandatory; a PID or occupied port alone is
never trusted. The registry lock stays held for the entire service lifetime.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import urllib.error
import urllib.request


def runtime_directory():
    base = Path(os.environ.get('XDG_RUNTIME_DIR') or tempfile.gettempdir())
    directory = base / ('flydigi-settings-' + str(os.getuid()))
    directory.mkdir(mode=0o700, parents=False, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('设置服务目录必须属于当前用户，且权限为0700')
    return directory


def code_revision(root):
    digest = hashlib.sha256()
    for directory, suffix in (('tools', '*.py'), ('ui', '*')):
        for path in sorted((Path(root) / directory).glob(suffix)):
            if path.is_file():
                digest.update(path.name.encode())
                digest.update(path.read_bytes())
    return digest.hexdigest()


class ServiceRegistry:
    def __init__(self, root, directory=None):
        self.root = str(Path(root).resolve())
        key = hashlib.sha256(self.root.encode()).hexdigest()[:24]
        directory = Path(directory) if directory is not None else runtime_directory()
        self.path = directory / (key + '.json')
        self.lock_path = directory / (key + '.lock')
        self.fd = None

    def acquire(self):
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError('设置服务锁文件不安全')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return False
            self.fd = fd
            return True
        except BaseException:
            os.close(fd)
            raise

    def publish(self, port, token, revision):
        record = dict(root=self.root, pid=os.getpid(), port=port, token=token, revision=revision)
        fd, temporary = tempfile.mkstemp(dir=self.path.parent, prefix='.settings-')
        try:
            with os.fdopen(fd, 'w') as file:
                json.dump(record, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def probe(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(fd, 'r') as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError('设置服务记录不安全')
                raw = file.read(8193)
            if len(raw) > 8192:
                return None
            record = json.loads(raw)
            port = record.get('port')
            if record.get('root') != self.root or type(port) is not int or not 1 <= port <= 65535:
                return None
            if not isinstance(record.get('token'), str) or not record['token']:
                return None
            # No proxy environment variables or redirect-based service adoption.
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs):
                    return None
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            request = urllib.request.Request(f'http://127.0.0.1:{port}/api/service',
                                           headers={'X-Settings-Token': record['token']})
            with opener.open(request, timeout=2) as response:
                data = json.loads(response.read(8193))
            if data.get('root') != self.root or data.get('pid') != record.get('pid') or data.get('service') != 'flydigi-settings':
                return None
            return {**record, 'revision': data.get('revision')}
        except urllib.error.HTTPError as exc:
            exc.close()
            return None
        except (OSError, ValueError, urllib.error.URLError):
            return None

    def wait_for_service(self, seconds=4):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            record = self.probe()
            if record:
                return record
            time.sleep(.1)
        return None

    def close(self):
        if self.fd is not None:
            try:
                self.path.unlink(missing_ok=True)
            finally:
                os.close(self.fd)
                self.fd = None


def desktop_shortcut(root, destination=None):
    """Install only on explicit --install-shortcut; never start the service."""
    root = Path(root).resolve()
    destination = Path(destination) if destination else Path.home() / '.local/share/applications/flydigi-xhaptics.desktop'
    script = str(root / 'settings.sh')
    if any(ord(c) < 32 for c in script):
        raise ValueError('快捷方式路径包含控制字符')
    # Desktop Entry quoting differs from shell quoting. Escape reserved chars
    # inside the quoted executable argument, including literal field-code %.
    script = script.replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%')
    text = ('[Desktop Entry]\nType=Application\nName=Flydigi XHaptics\n'
            'Comment=打开本地触觉设置，不自动启动输出\n'
            f'Exec=bash "{script}"\nIcon=input-gaming\nTerminal=true\nCategories=Settings;Game;\n')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink():
        raise ValueError('拒绝覆盖符号链接快捷方式')
    destination.write_text(text)
    return destination
