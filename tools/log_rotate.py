#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Size-bounded log writer for the UI supervisor's stdout pipe.

A long continuous session prints one result dump per 30 s cycle, so a single
``supervisor.log`` grows without bound. A child's stdout is a pipe read by a
thread that feeds this writer; each file is capped at ``max_bytes`` and older
files shift to ``name.1`` .. ``name.N``. The child's stdio contract is
unchanged (it still writes to fd 1). Pure and offline-testable; no device
access.
"""
import os
from pathlib import Path


class LogRotator:
    def __init__(self, path, max_bytes=262144, backups=2, append=False):
        if max_bytes <= 0:
            raise ValueError('max_bytes must be positive')
        if backups < 0:
            raise ValueError('backups must be non-negative')
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.backups = backups
        self.file = self.path.open('ab' if append else 'wb')
        self.size = self.file.tell()

    def _backup(self, index):
        return self.path.with_name(self.path.name + f'.{index}')

    def write(self, data):
        if self.size + len(data) > self.max_bytes:
            self._rotate()
        self.file.write(data)
        self.file.flush()
        self.size += len(data)

    def _rotate(self):
        self.file.close()
        if self.backups:
            for index in range(self.backups - 1, 0, -1):
                older = self._backup(index)
                newer = self._backup(index + 1)
                if older.exists():
                    os.replace(older, newer)
            os.replace(self.path, self._backup(1))
        self.file = self.path.open('wb')
        self.size = 0

    def close(self):
        try:
            self.file.close()
        except ValueError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
