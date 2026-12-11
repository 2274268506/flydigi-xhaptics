# SPDX-License-Identifier: GPL-3.0-or-later
"""Real local flock and harmless Python children; no device or audio access."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
from output_owner import output_lease, OutputBusy


class Lease(unittest.TestCase):
    def test_exclusion_does_not_truncate_existing_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'owner.lock'
            with output_lease(True,path=path):
                raw=path.read_bytes()
                with self.assertRaises(OutputBusy):
                    with output_lease(True,path=path):pass
                self.assertEqual(path.read_bytes(),raw)
            with output_lease(True,path=path):pass

    def test_child_keeps_lease_after_parent_closes_its_fd(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'owner.lock'
            code='''import sys,time
sys.path.insert(0,sys.argv[1])
from output_owner import output_lease
with output_lease(True,int(sys.argv[3]),path=sys.argv[2]):
 print("ready",flush=True)
 time.sleep(0.3)
'''
            with output_lease(True,path=path) as fd:
                child=subprocess.Popen([sys.executable,'-c',code,str(TOOLS),str(path),str(fd)],
                                       pass_fds=(fd,),stdout=subprocess.PIPE,text=True)
                self.assertEqual(child.stdout.readline().strip(),'ready')
            try:
                with self.assertRaises(OutputBusy):
                    with output_lease(True,path=path):pass
                self.assertEqual(child.wait(timeout=3),0)
                with output_lease(True,path=path):pass
            finally:
                if child.poll() is None:child.terminate();child.wait(timeout=3)
                child.stdout.close()

    def test_capture_only_does_not_create_output_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'owner.lock'
            with output_lease(False,path=path) as fd:self.assertIsNone(fd)
            self.assertFalse(path.exists())
            with self.assertRaises(ValueError):
                with output_lease(False,5,path=path):pass

    def test_child_exit_does_not_unlock_living_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'owner.lock'
            code='''import sys
sys.path.insert(0,sys.argv[1])
from output_owner import output_lease
with output_lease(True,int(sys.argv[3]),path=sys.argv[2]):
 pass
'''
            with output_lease(True,path=path) as fd:
                child=subprocess.run([sys.executable,'-c',code,str(TOOLS),str(path),str(fd)],pass_fds=(fd,),timeout=3)
                self.assertEqual(child.returncode,0)
                with self.assertRaises(OutputBusy):
                    with output_lease(True,path=path):pass

    def test_wrong_inherited_fd_and_symlink_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'owner.lock';path.write_text('')
            wrong=Path(tmp)/'wrong';wrong.write_text('')
            fd=os.open(wrong,os.O_RDWR)
            with self.assertRaises(ValueError):
                with output_lease(True,fd,path=path):pass
            link=Path(tmp)/'link';link.symlink_to(path)
            with self.assertRaises(OSError):
                with output_lease(True,path=link):pass


if __name__ == '__main__':unittest.main()
