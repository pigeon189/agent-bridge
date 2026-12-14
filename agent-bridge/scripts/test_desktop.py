import io
import json
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

import desktop
import wake


class DesktopTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.b = b = wake.Bridge(folder.name)
        self.addCleanup(b.close)
        b.db.executescript(wake.SCHEMA)
        self.sender = b.register('发起','codex')['agent']
        self.target = b.register('接收','dsh')['agent']
        self.g = b.create(self.sender,'桌面')['id']
        b.join(self.target,self.g)
        b.checkpoint(self.target,self.g,'waiting_peer','测试','等候')
        self.runner = Mock(return_value='returned')

    def arm(self,mode):
        wake.bind(self.b,self.g,self.target,self.sender,'session-'+str(uuid.uuid4()),self.b.home,1,5,mode=mode)
        self.b.send(self.sender,self.g,'测试',self.target,'task')

    def tick(self,status):
        with patch.object(desktop,'route',return_value={'status':status}):
            return wake.tick(self.b,self.runner)

    def test_manual(self):
        self.arm('manual')
        self.assertIsNone(self.tick('online'))
        self.runner.assert_not_called()

    def test_offline_requeues(self):
        self.arm('desktop')
        self.assertEqual(self.tick('offline')['result'],'offline')
        self.assertEqual(self.b.db.execute('select remaining from wake_rules').fetchone()[0],1)
        self.b.db.execute('update wake_rules set next_at=0')
        self.assertEqual(self.tick('accepted')['result'],'accepted')
        self.assertIsNone(self.tick('accepted'))
        self.runner.assert_not_called()

    def test_auto_ambiguous(self):
        self.arm('auto')
        self.assertEqual(self.tick('unknown')['result'],'unknown')
        self.runner.assert_not_called()
        self.assertIsNone(self.tick('offline'))

    def test_auto_explicit_offline(self):
        self.arm('auto')
        self.assertEqual(self.tick('offline')['result'],'returned')
        self.runner.assert_called_once()

    def test_host_timeout(self):
        with patch.object(desktop,'DSH',self.b.home):
            self.assertFalse(desktop.available('dsh'))
            (desktop.DSH/'host.json').write_text(json.dumps({'version':1,'time':time.time()*1000}))
            self.assertEqual(desktop.dsh({'cwd':self.b.home},'test',.01)['status'],'unknown')
            self.assertFalse(list(desktop.DSH.glob('*.req')))

    def test_codex_busy(self):
        p=Mock()
        p.stdout=io.BytesIO(b'{"id":1,"result":{}}\n'+json.dumps({'id':3,'result':{'thread':{
            'id':'thread','cwd':str(self.b.home),'status':{'type':'active'}}}}).encode())
        with patch('desktop.shutil.which',return_value='codex'),patch('desktop.subprocess.Popen',return_value=p):
            result=desktop.codex({'sid':'thread','cwd':self.b.home},'test')
        self.assertEqual(result['status'],'busy')
        self.assertEqual(p.stdin.write.call_count,3)
