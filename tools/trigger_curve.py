# SPDX-License-Identifier: GPL-3.0-or-later
"""Three-point monotone trigger response curve (travel % -> strength %).

Piecewise cubic Hermite interpolation. Tangents follow the Fritsch-Carlson
rule: the middle tangent is a weighted harmonic mean (zero at a local extremum),
and each end tangent is limited to three times its segment slope so each segment
stays monotone between its handles. The design (three handles, monotone segments,
zero below the first handle, hold above the last) follows the MIT-licensed
DfoVibration-Xbox-Trigger project; this is an independent implementation.

Offline only: nothing in the device path calls this module yet.
"""
import math

PERCENT_MAX = 100.0


def _point(value):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError('each point must be a (travel_pct, strength_pct) pair')
    travel, strength = value
    for name, number in (('travel_pct', travel), ('strength_pct', strength)):
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number) \
                or not 0.0 <= number <= PERCENT_MAX:
            raise ValueError('%s must be finite and within 0..100' % name)
    return float(travel), float(strength)


class TriggerCurve:
    def __init__(self, points):
        if len(points) != 3:
            raise ValueError('a trigger curve has exactly three points')
        pts = sorted((_point(p) for p in points), key=lambda p: p[0])
        self.points = pts
        self._tangents = self._fit(pts)

    @staticmethod
    def _fit(pts):
        (xa, ya), (xb, yb), (xc, yc) = pts
        h0, h1 = xb - xa, xc - xb
        if h0 == 0 or h1 == 0:
            return None                          # coincident handles: use linear segments
        d0, d1 = (yb - ya) / h0, (yc - yb) / h1
        if d0 * d1 <= 0:
            mb = 0.0                             # local extremum keeps the middle flat
        else:
            w1, w2 = 2 * h1 + h0, h1 + 2 * h0
            mb = (w1 + w2) / (w1 / d0 + w2 / d1)
        # Fritsch-Carlson limit: keep each tangent within 3x its adjoining segment slope.
        ma = _limit(d0, d0)
        mc = _limit(d1, d1)
        mb = _limit(_limit(mb, d0), d1)
        return ma, mb, mc, d0, d1

    def strength_at(self, travel_pct):
        """Strength (0..100) for a travel percentage (0..100)."""
        if isinstance(travel_pct, bool) or not isinstance(travel_pct, (int, float)) \
                or not math.isfinite(travel_pct) or not 0.0 <= travel_pct <= PERCENT_MAX:
            raise ValueError('travel_pct must be finite and within 0..100')
        (xa, ya), (xb, yb), (xc, yc) = self.points
        if travel_pct < xa:
            return 0.0
        if travel_pct >= xc:
            return yc
        if self._tangents is None:
            if travel_pct < xb:
                return ya + (yb - ya) * (travel_pct - xa) / (xb - xa)
            return yb + (yc - yb) * (travel_pct - xb) / (xc - xb)
        ma, mb, mc, d0, d1 = self._tangents
        if travel_pct < xb:
            x0, y0, x1, y1, m0, m1, span = xa, ya, xb, yb, ma, mb, xb - xa
        else:
            x0, y0, x1, y1, m0, m1, span = xb, yb, xc, yc, mb, mc, xc - xb
        t = (travel_pct - x0) / span
        h00 = 2 * t ** 3 - 3 * t ** 2 + 1
        h10 = t ** 3 - 2 * t ** 2 + t
        h01 = -2 * t ** 3 + 3 * t ** 2
        h11 = t ** 3 - t ** 2
        value = h00 * y0 + h10 * span * m0 + h01 * y1 + h11 * span * m1
        return min(PERCENT_MAX, max(0.0, value))


def _limit(tangent, slope):
    if slope == 0:
        return 0.0
    if tangent * slope <= 0:
        return 0.0
    bound = 3.0 * abs(slope)
    return math.copysign(min(abs(tangent), bound), slope)
