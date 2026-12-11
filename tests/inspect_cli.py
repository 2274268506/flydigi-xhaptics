# SPDX-License-Identifier: GPL-3.0-or-later
"""CLI error path only: impossible device selection prevents all device opens."""
import json
import subprocess
import sys

result = subprocess.run([sys.argv[1], '--device', '/__nonexistent_inspect_test__'],
                        capture_output=True, text=True, timeout=3)
assert result.returncode == 1, result
data = json.loads(result.stdout)
assert data['device'] == '' and data['identity'] is None
assert data['error'] and data['motor_commands_sent'] == 0
assert data['identity_query_sent'] is False
assert data['raw_replies_hex'] == []
assert subprocess.run([sys.argv[1], '--help'], capture_output=True).returncode == 0
