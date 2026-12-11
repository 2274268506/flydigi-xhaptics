# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only preflight for direct PCM mode.

Reports three facts: whether the output lease is free, whether the forward socket
is bound by a consumer, and whether the controller's HID interfaces are visible.
It never takes the lease, opens a HID node, writes a device, or starts a process.
"""
from pathlib import Path

from output_owner import owner_busy
from pcm_session_gate import PcmGateError, check_socket_ready
from controller_selection import candidates
from direct_lifecycle import PREPARED, CONSUMER_READY


def lease_state(path=None):
    try:
        busy = owner_busy(path)
    except (OSError, ValueError) as exc:
        return {'ok': False, 'detail': 'lease not readable: ' + str(exc)}
    return {'ok': not busy, 'detail': 'output lease held by another process' if busy else 'output lease free'}


def socket_state(socket_path):
    if not socket_path:
        return {'ok': False, 'detail': 'no forward socket prepared'}
    try:
        check_socket_ready(str(socket_path))
        return {'ok': True, 'detail': 'consumer socket is bound and private'}
    except PcmGateError as exc:
        return {'ok': False, 'detail': str(exc)}


def controller_state(sysfs_candidates=None):
    found = candidates() if sysfs_candidates is None else sysfs_candidates
    if not found:
        return {'ok': False, 'detail': 'controller HID interface not visible'}
    return {'ok': True, 'detail': '%d HID interface(s) visible' % len(found), 'paths': found}


def preflight(socket_path=None, lock=None, sysfs_candidates=None):
    """Return the three read-only checks and whether all of them pass."""
    checks = {'lease': lease_state(lock), 'socket': socket_state(socket_path),
              'controller': controller_state(sysfs_candidates)}
    return {'ok': all(item['ok'] for item in checks.values()), 'checks': checks}


def guards(socket_path=None, lock=None, sysfs_candidates=None):
    """Lifecycle guards built from the same read-only checks.

    PREPARED needs the forward path to exist; CONSUMER_READY needs the socket bound
    by a consumer, a free output lease and a visible controller.
    """
    def prepared():
        state = socket_state(socket_path)
        return (True, '') if socket_path else (False, state['detail'])

    def consumer_ready():
        report = preflight(socket_path, lock, sysfs_candidates)
        failed = [name + ': ' + item['detail'] for name, item in report['checks'].items() if not item['ok']]
        return (not failed, '; '.join(failed))

    return {PREPARED: prepared, CONSUMER_READY: consumer_ready}
