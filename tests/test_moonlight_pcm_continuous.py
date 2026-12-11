#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""C++ raw PCM export: continuous mode is not bounded by the recording budget."""
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r'''#include "MoonlightFeedbackExport.h"
#include <chrono>
#include <thread>
int main(){
    using namespace xhaptics_feedback;
    resetPcmObservation();
    if(!registerPcmSlot(0,10))return 2;
    static uint8_t pcm[240*4];
    for(unsigned n=0;n<2600;++n){
        if(!observePcm(0,n,pcm,240))return 3;
        std::this_thread::sleep_for(std::chrono::microseconds(50));
    }
    unregisterPcmSlot(0,10);
    return 0;
}
'''


def run_fixture(binary, env_extra):
    """Run the fixture while draining the receiver, so the socket buffer never overflows."""
    with tempfile.TemporaryDirectory(prefix='pcmcont-') as directory:
        os.chmod(directory, 0o700)
        path = Path(directory) / 'rx.sock'
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        server.bind(str(path))
        path.chmod(0o600)
        server.setblocking(False)
        env = {k: v for k, v in os.environ.items() if not k.startswith('XHAPTICS_FEEDBACK_')}
        env.update(XHAPTICS_FEEDBACK_SOCKET=str(path), XHAPTICS_FEEDBACK_PLAYER='0',
                   XHAPTICS_FEEDBACK_OBSERVE_ONLY='1', XHAPTICS_FEEDBACK_PCM_OBSERVE='1')
        env.update(env_extra)
        proc = subprocess.Popen([str(binary)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        count = 0
        import time
        deadline = time.monotonic() + 30
        while proc.poll() is None and time.monotonic() < deadline:
            try:
                while True:
                    if server.recv(4096).startswith(b'XHPC'):
                        count += 1
            except BlockingIOError:
                time.sleep(0.001)
        try:
            while True:
                if server.recv(4096).startswith(b'XHPC'):
                    count += 1
        except BlockingIOError:
            pass
        proc.wait(timeout=5)
        proc.stdout.close()
        proc.stderr.close()
        server.close()
        return proc.returncode, count


class ContinuousRawPcm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='pcmcont-build-')
        source = Path(cls.tmp.name) / 'fixture.cpp'
        source.write_text(FIXTURE, encoding='utf-8')
        cls.binary = Path(cls.tmp.name) / 'fixture'
        subprocess.run(['c++', '-std=c++17', '-pthread', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                        '-I' + str(ROOT / 'src'), str(source), '-o', str(cls.binary)],
                       capture_output=True, check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_continuous_mode_forwards_beyond_budget(self):
        code, count = run_fixture(self.binary, {'XHAPTICS_FEEDBACK_PCM_CONTINUOUS': '1'})
        self.assertEqual(code, 0)
        self.assertGreater(count, 2000)

    def test_default_mode_stays_bounded_without_recording_window(self):
        code, count = run_fixture(self.binary, {})
        self.assertEqual(code, 0)
        self.assertEqual(count, 0)


if __name__ == '__main__':
    unittest.main()
