# SPDX-License-Identifier: GPL-3.0-or-later
"""Private temporary registries and inert loopback fixtures only."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import subprocess
import select
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from settings_service import ServiceRegistry, code_revision, desktop_shortcut
from socket_test_support import skip_if_sandbox_network_denied


class Discovery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.directory=self.root/'runtime';self.directory.mkdir(mode=0o700)
        self.registry=ServiceRegistry(self.root,self.directory)

    def tearDown(self):
        self.registry.close();self.tmp.cleanup()

    def test_lock_serializes_start_and_cleans_record(self):
        self.assertTrue(self.registry.acquire())
        other=ServiceRegistry(self.root,self.directory)
        self.assertFalse(other.acquire())
        self.registry.publish(12345,'fixture-token','v1')
        self.assertEqual(self.registry.path.stat().st_mode&0o777,0o600)
        other.close()
        self.assertTrue(self.registry.path.exists())
        self.registry.close()
        self.assertFalse(self.registry.path.exists())
        self.assertTrue(other.acquire());other.close()

    def test_different_project_is_not_reused(self):
        self.registry.acquire();self.registry.publish(12345,'fixture','v1')
        other=ServiceRegistry(self.root/'elsewhere',self.directory)
        self.assertNotEqual(other.path,self.registry.path)
        self.assertIsNone(other.probe())

    def test_authenticated_probe_reuses_only_matching_service(self):
        root=str(self.root.resolve());seen=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                seen.append(self.path)
                valid=self.path=='/api/service' and self.headers.get('X-Settings-Token')=='fixture'
                self.send_response(200 if valid else 403);self.end_headers()
                self.wfile.write(json.dumps({'service':'flydigi-settings','root':root,
                    'pid':os.getpid(),'revision':'fixture-revision'} if valid else {}).encode())
        try:
            server=HTTPServer(('127.0.0.1',0),Handler)
        except PermissionError as exc:
            skip_if_sandbox_network_denied(self, exc, 'loopback HTTP socket')
            raise
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            self.registry.acquire();self.registry.publish(server.server_port,'fixture','fixture-revision')
            record=self.registry.probe()
            self.assertEqual(record['revision'],'fixture-revision')
            self.assertEqual(seen,['/api/service'])
            self.registry.publish(server.server_port,'wrong','fixture-revision')
            self.assertIsNone(self.registry.probe())
        finally:server.shutdown();server.server_close();thread.join(timeout=2)

    def test_stale_or_insecure_record_is_not_adopted(self):
        self.registry.acquire();self.registry.publish(1,'fixture','old')
        self.assertIsNone(self.registry.probe())
        self.registry.path.chmod(0o644)
        self.assertIsNone(self.registry.probe())
        self.registry.path.unlink();self.registry.path.symlink_to(self.root/'outside')
        self.assertIsNone(self.registry.probe())

    def test_code_revision_changes_only_when_source_changes(self):
        (self.root/'tools').mkdir();(self.root/'ui').mkdir()
        (self.root/'tools/tool.py').write_text('one')
        first=code_revision(self.root)
        (self.root/'tools/tool.py').write_text('two')
        self.assertNotEqual(code_revision(self.root),first)

    def test_shortcut_contains_no_output_command_and_quotes_project(self):
        path=desktop_shortcut(self.root/'space path',self.root/'app.desktop')
        content=path.read_text()
        self.assertIn('Exec=bash "',content)
        self.assertIn('space path/settings.sh"',content)
        self.assertIn('Terminal=true',content)
        self.assertNotIn('--run',content)
        self.assertNotIn('live_supervisor',content)

    def test_second_launcher_reuses_authenticated_inert_service(self):
        tools=str(Path(__file__).resolve().parents[1]/'tools')
        script='''import sys
sys.path.insert(0,sys.argv.pop(1))
import settings_ui
original=settings_ui.make_server
class InertRuntime:
 def status(self):return {'phase':'idle','active':False}
 def close(self):pass
 def start(self,*args):raise ValueError('fixture forbids output')
 def stop(self,*args):raise ValueError('fixture forbids output')
settings_ui.make_server=lambda **kw:original(runtime=InertRuntime(),**kw)
settings_ui.main()
'''
        command=[sys.executable,'-u','-c',script,tools,'--reuse','--port','0']
        env=dict(os.environ,XDG_RUNTIME_DIR=str(self.directory))
        first=subprocess.Popen(command,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            ready=[]
            deadline=time.monotonic()+5
            while time.monotonic()<deadline and not ready:
                if first.poll() is not None:
                    error=first.stderr.read()
                    if 'Operation not permitted' in error or 'PermissionError' in error:
                        self.skipTest('sandbox denied loopback HTTP socket (EPERM)')
                    self.fail('settings service exited before startup: '+error)
                try:
                    ready=select.select([first.stdout],[],[],.1)[0]
                except PermissionError as exc:
                    skip_if_sandbox_network_denied(self, exc, 'loopback HTTP socket')
                except OSError as exc:
                    if getattr(exc, 'errno', None) == 1:
                        self.skipTest('sandbox denied loopback HTTP socket (EPERM)')
                    raise
            if not ready and first.poll() is not None:
                error=first.stderr.read()
                if 'Operation not permitted' in error or 'PermissionError' in error:
                    self.skipTest('sandbox denied loopback HTTP socket (EPERM)')
                self.fail('settings service exited before startup: '+error)
            if not ready:
                self.fail('settings service did not write its startup lines')
            self.assertTrue(ready)
            header=first.stdout.readline();url=first.stdout.readline().strip()
            if not header:
                error=first.stderr.read()
                if 'Operation not permitted' in error or 'PermissionError' in error:
                    self.skipTest('sandbox denied loopback HTTP socket (EPERM)')
                self.fail('settings service wrote no startup header: '+error)
            self.assertIn('明确点击启动后采集/输出',header)
            self.assertIn('127.0.0.1:',url)
            try:
                second=subprocess.run(command,env=env,text=True,capture_output=True,timeout=8,check=True)
            except subprocess.CalledProcessError as exc:
                if 'Operation not permitted' in exc.stderr or 'PermissionError' in exc.stderr:
                    self.skipTest('sandbox denied loopback HTTP socket (EPERM)')
                raise
            self.assertIn('已复用本项目设置服务',second.stdout)
            self.assertIn(url,second.stdout)
            self.assertIsNone(first.poll())
        finally:
            first.terminate();first.wait(timeout=5)
            first.stdout.close();first.stderr.close()
        records=list((self.directory/('flydigi-settings-'+str(os.getuid()))).glob('*.json'))
        self.assertEqual(records,[])


if __name__=='__main__':unittest.main()
