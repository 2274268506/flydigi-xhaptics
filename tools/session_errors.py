# SPDX-License-Identifier: GPL-3.0-or-later
"""Stable machine-readable session faults; messages remain human-readable."""


class SessionError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details

    def result_fields(self):
        return {'error': str(self), 'error_code': self.code, 'error_details': self.details}


class RuntimeConflict(ValueError):
    """A requested UI operation conflicts with the current runtime state."""
