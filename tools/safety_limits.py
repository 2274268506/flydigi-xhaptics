# SPDX-License-Identifier: GPL-3.0-or-later
"""Single source of the runtime sample cap for grip and trigger output.

Offline experiment tools (converter presets, probes) keep their own 0.06 values
and are not governed by this constant.
"""
import math

SAMPLE_CAP = 0.30

# Hard admission ceiling used by trigger_route.frame_allowed, the last check before a frame is
# written. It is a separate literal on purpose: the runtime cap must never be able to exceed it,
# so raising SAMPLE_CAP alone is refused at import time until this value is raised deliberately too.
WIRE_CEILING = 0.30

if SAMPLE_CAP > WIRE_CEILING:
    raise ValueError('SAMPLE_CAP %s exceeds the wire admission ceiling %s' % (SAMPLE_CAP, WIRE_CEILING))


def check_cap(value, name='sample cap'):
    """Return value if it is a finite number within (0, SAMPLE_CAP]; else raise."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not 0 < value <= SAMPLE_CAP:
        raise ValueError(name + ' must be finite and within (0, %s]' % SAMPLE_CAP)
    return float(value)
