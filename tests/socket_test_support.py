# SPDX-License-Identifier: GPL-3.0-or-later
"""Helpers for tests that require kernel Unix/loopback socket capabilities."""
import errno
import unittest


def skip_if_sandbox_network_denied(testcase, error, operation):
    """Skip only explicit sandbox EPERM; propagate all other fixture failures."""
    if isinstance(error, PermissionError) and error.errno == errno.EPERM:
        testcase.skipTest('sandbox denied %s (EPERM)' % operation)

