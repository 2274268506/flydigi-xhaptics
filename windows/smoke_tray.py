# SPDX-License-Identifier: GPL-3.0-or-later
"""Interactive Windows desktop check using the packaged runtime. No HID or play requests."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json

from win_tray import EXIT, Tray
from win_web import Server, run_tray


def check(server, tray):
    http = HTTPConnection(server.host, timeout=5)
    try:
        http.request('GET', '/')
        response = http.getresponse()
        if response.status != 200 or not response.read():
            raise RuntimeError('Dashboard unavailable')
        headers = {'Content-Type': 'application/json', 'Origin': 'http://' + server.host,
                   'X-Token': server.token}
        http.request('POST', '/api', b'{"action":"status"}', headers)
        response = http.getresponse()
        state = json.load(response)
        if response.status != 200 or not state['tray'] or state['phase'] != 'idle' or state['task'] is not None:
            raise RuntimeError('Expected an idle tray service')
    finally:
        http.close()
        tray.action(EXIT)


if __name__ == '__main__':
    with Server() as server, Tray(server).installed() as tray, ThreadPoolExecutor(1) as worker:
        server.app.publish(tray=True)
        result = worker.submit(check, server, tray)
        run_tray(server, tray)
        result.result()
    print('PASS: Windows tray, dashboard, idle status and exit')
