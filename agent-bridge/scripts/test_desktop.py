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

    def test_zcode_index(self):
        import sqlite3
        index = self.b.home/'tasks-index.sqlite'
        db = sqlite3.connect(index)
        db.executescript("""
            CREATE TABLE projects(project_id,host_id,deleted);
            INSERT INTO projects VALUES ('p','local',0);
            CREATE TABLE project_roots(project_id,root_path,is_primary);
            CREATE TABLE tasks(project_id,task_id,host_id,deleted,archived,workspace_path,provider,model,meta_json);
        """)
        db.execute("INSERT INTO project_roots VALUES ('p',?,1)",(str(self.b.home),))
        db.execute("INSERT INTO tasks VALUES ('p','sess_1','local',0,0,?,'glm','a/b',?)",
                   (str(self.b.home),json.dumps(dict(thoughtLevel='max'))))
        db.commit()
        db.close()
        r=dict(sid='sess_1',provider='a',model='b',effort='max')
        self.assertEqual(desktop.zproject(index,self.b.home,r),dict(projectId='p'))
        self.assertEqual(desktop.zproject(index,self.b.home.parent,r)['status'],'workspace')
        self.assertEqual(desktop.zproject(index,self.b.home,dict(r,effort='low'))['status'],'model')
        self.assertEqual(desktop.zproject(index,self.b.home,dict(r,sid='sess_2'))['status'],'session')

    def test_zcode_model_intersection(self):
        r=dict(cwd=self.b.home)
        m=dict(provider='a',model='b',levels=['max'])
        with patch.object(desktop,'heartbeat',return_value=dict(id='h')), patch.object(
                desktop.candidates,'zconfig',return_value=self.b.home/'config.json'), patch.object(
                desktop,'zproject',return_value={'projectId':'p'}), patch.object(desktop.candidates,
                'catalog',return_value=[m,dict(m,provider='other')]), patch.object(desktop,
                'exchange',return_value=dict(status='online',models=[dict(provider='a',model='b')])) as call:
            self.assertEqual(desktop.zcode(r,op='models')['models'],[m])
            self.assertEqual(desktop.zcode(dict(r,provider='a',model='b',effort='low'),'demo')['status'],'model')
            self.assertEqual(call.call_count,1)
