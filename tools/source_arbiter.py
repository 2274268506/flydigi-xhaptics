# SPDX-License-Identifier: GPL-3.0-or-later
"""Manual selection of the grip output source: DSP audio or native PCM.

Exactly one source is active, chosen explicitly by the user. There is no
automatic detection, so the two paths never mix. Pure logic: it opens no
device and touches no output.
"""

SOURCES = ('dsp', 'pcm')


class ManualSource:
    def __init__(self, source='dsp'):
        self.source = self._check(source)

    @staticmethod
    def _check(source):
        if source not in SOURCES:
            raise ValueError('source must be one of ' + ', '.join(SOURCES))
        return source

    def set_source(self, source):
        self.source = self._check(source)

    def dsp_allowed(self):
        return self.source == 'dsp'

    def pcm_allowed(self):
        return self.source == 'pcm'
