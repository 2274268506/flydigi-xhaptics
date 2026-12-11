#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Run ONE cap_ramp_probe level on one grip for 10 s with the current baseline.
#
#   bash tools/probe_level.sh LEVEL [CONFIRM_LEVEL]
#
# LEVEL 1..25 needs no confirmation. Above 25 repeat the level as CONFIRM_LEVEL
# (typo guard), e.g.  bash tools/probe_level.sh 28 28
# SIDE=right bash tools/probe_level.sh 8     # pick the other grip (default left)
#
# Running this script is your assertion that Moonlight's native rumble is off and
# that you are holding the grip. It is refused for root: the controller nodes are
# readable and writable for members of the input group, and evidence files must
# stay owned by your user.
set -eu
if [ "$(id -u)" -eq 0 ]; then
    echo "refusing to run as root; leave the root shell first (exit)" >&2
    exit 2
fi
level=${1:?usage: bash tools/probe_level.sh LEVEL [CONFIRM_LEVEL]}
cd "$(dirname "$0")/.."
baseline=evidence/baseline-check-20261208T122725.604221Z-2edb3be8811b/snapshot.json
side=${SIDE:-left}
args=(--baseline "$baseline" --level "$level" --side "$side" --seconds 10 --run --moonlight-rumble-off)
if [ -n "${2:-}" ]; then
    args+=(--confirm-level "$2")
fi
echo "probe: level $level, $side grip, 10 s, Moonlight native rumble asserted off" >&2
exec python3 tools/cap_ramp_probe.py "${args[@]}"
