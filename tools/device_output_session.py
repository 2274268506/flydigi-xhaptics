# SPDX-License-Identifier: GPL-3.0-or-later
"""One verified output lifetime on an already opened and claimed controller.

The caller owns the descriptor and claim. This object never reopens a device
and never reuses admission or restore frames for a second output lifetime.
"""
from contextlib import contextmanager
import time

from controller_selection import identity_matches, read_identity_ready
from grip_probe import read_preflight_verified, read_ram_verified, read_ram_after, cleanup_output
from session_errors import SessionError


class DeviceOutputSession:
    def __init__(self, ctrl, audit, protocol, baseline, frames, result):
        self.ctrl, self.audit, self.protocol = ctrl, audit, protocol
        self.baseline, self.frames, self.result = baseline, frames, result
        self.phase = 'new'
        self.before = None

    def verify(self):
        if self.phase != 'new':
            raise ValueError('Device session admission cannot be reused')
        self.phase = 'verifying'
        try:
            checks = read_preflight_verified(self.ctrl, self.protocol, self.baseline, accept_checksum_change=True)
            state = checks['configuration_current']
            self.result['device_preflight'] = checks
            changed = [k for k, v in checks['identity'].items() if not v['matches']]
            if not checks['uuid_matches']:
                changed.append('UUID')
            if state[0] != self.baseline['status_before'][0]:
                changed.append('active slot')
            if changed:
                code = 'device_slot_changed' if changed == ['active slot'] else 'device_identity_changed'
                raise SessionError(code, 'Device state changed (' + ', '.join(changed) +
                                   '); output refused. Stop output and use the UI read-only baseline comparison; no automatic acceptance.', fields=changed)
            self.before = read_ram_verified(self.protocol, dict(self.baseline, ram={'6': self.baseline['ram']['6']}))
            self.ctrl.check_connected()
            current_info, current_uuid = read_identity_ready(self.protocol)
            if (current_uuid != self.baseline['uid_before'] or
                    not identity_matches(current_info, self.baseline['info']) or
                    list(self.protocol.config_state())[0] != self.baseline['status_before'][0]):
                raise SessionError('device_changed_during_admission', 'Device state changed (identity or active slot during RAM check); output refused.')
            checks['configuration_checksum_mismatch'] = state != self.baseline['status_before']
        except Exception:
            self.phase = 'failed'
            raise
        self.phase = 'verified'

    def send(self, frame):
        if self.phase != 'output':
            raise ValueError('Motor output requires an active device session')
        return self.audit.send(self.ctrl.report_layout.wrap(frame), wait=0)

    @contextmanager
    def output(self):
        if self.phase != 'verified':
            raise ValueError('Motor initialization requires fresh device admission')
        setup, neutral, disable, restores = self.frames
        self.phase = 'output'
        self.audit.admitted = True
        try:
            try:
                for frame in setup:
                    self.send(frame)
                self.send(neutral)
                self.result['prefill_neutral_sent'] = True
                yield self
            finally:
                self.phase = 'cleaning'
                started = time.monotonic_ns()
                cleanup_output(self.audit, self.ctrl, self.protocol, self.baseline,
                               self.before, neutral, disable, restores, self.result)
                self.result['device_cleanup_ms'] = (time.monotonic_ns() - started) / 1e6
            after = read_ram_after(self.protocol, self.before.keys())
            self.result['ram_unchanged'] = self.before == after
            self.result['config_state_after'] = self.protocol.config_state()
            self.result['cleanup_limit'] = 'Runtime replay write completion and RAM equality do not prove live-mode restoration'
        finally:
            self.audit.admitted = False
            self.phase = 'closed'
