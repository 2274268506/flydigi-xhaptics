#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# Let xdg-open honor the desktop default rather than a shell BROWSER override.
unset BROWSER
exec python3 "$project_dir/tools/settings_ui.py" --open --reuse --port 18769 "$@"
