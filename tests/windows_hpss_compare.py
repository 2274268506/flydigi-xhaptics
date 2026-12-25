# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional offline comparison using only local profiles and synthetic noise."""
from pathlib import Path
import random
import struct
import subprocess
import tempfile


def main():
    root = Path(__file__).resolve().parents[1]
    module = root/'reference/openflydigi/xhaptics'
    profiles = root/'resources-local/dsp_profiles'
    paths = [profiles/'grip_dsp/hpss-balanced.json', profiles/'trigger_dsp/hpss-punch.json',
             profiles/'auto_gain/responsive.json']
    src = random.Random(84).randbytes(2048*240)
    with tempfile.TemporaryDirectory() as directory:
        worker, reference = Path(directory)/'worker', Path(directory)/'reference'
        for exe, source in ((worker, root/'windows/hpss.go'), (reference, './cmd/xhaptics-render')):
            subprocess.run(['go', 'build', '-o', exe, source], cwd=module, check=True)
        request = b''.join(b'\0'+src[i:i+2048] for i in range(0, len(src), 2048))
        data = subprocess.check_output([worker, *paths], input=request)
        assert data.startswith(b'XH01')
        data = data[4:]
        frames = []
        while data:
            n = data[0]
            assert n in (10, 11)
            frames.extend(struct.iter_unpack('<ffff', data[1:1+16*n]))
            data = data[1+16*n:]
        assert len(frames) == 2560
        for side in (0, 1):
            expected = subprocess.check_output([reference, '-profile', paths[side],
                                                '-auto-gain', paths[2]], input=src)
            actual = b''.join(struct.pack('<ff', *f[2*side:2*side+2]) for f in frames)
            # The reference CLI flushes one additional zero-padded hop on EOF.
            assert actual == expected[:len(actual)] and any(actual)
            print(paths[side].name, len(frames), 'stereo pairs match')


if __name__ == '__main__':
    main()
