import tempfile
import unittest
from pathlib import Path
from uuid import uuid4
import wake


class WakeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.b = b = wake.Bridge(temp.name)
        self.addCleanup(b.close)
        b.db.executescript(wake.SCHEMA)
        self.a = b.register('Leader','codex')['agent']
        self.c = b.register('Coding','dsh')['agent']
        self.g = b.create(self.a,'测试')['id']
        b.join(self.c,self.g)
        b.db.execute("UPDATE member_runtime SET state='waiting_peer'")
        self.sid = 'session-'+str(uuid4())
        self.send()
        wake.bind(b,self.g,self.c,self.a,self.sid,temp.name,1,30)

    def send(self, kind='task'):
        return self.b.send(self.a,self.g,'不应出现在命令行',self.c,kind,compact=True)['message']['id']

    def test_filter_batch_and_limit(self):
        self.send('chat')
        self.b.send(self.a,self.g,'广播',kind='task')
        outsider = self.b.register('other','codex')['agent']
        self.b.join(outsider,self.g)
        self.b.send(outsider,self.g,'未授权',self.c,kind='question')
        self.assertIsNone(wake.claim(self.b))
        ids = [self.send(),self.send('question')]
        def run(r,prompt,home):
            self.assertIn('不应出现在命令行',prompt)
            args,_ = wake.command(r,'-',home)
            self.assertNotIn('不应出现在命令行',' '.join(args))
            self.assertEqual(r['sid'],self.sid)
            return 'returned'
        self.assertEqual(wake.tick(self.b,run)['ids'],ids)
        self.send()
        self.b.db.execute('UPDATE wake_log SET started=0')
        self.b.db.execute('UPDATE wake_rules SET next_at=0')
        self.assertIsNone(wake.claim(self.b))

    def test_pause_archive_ack(self):
        self.b.ack(self.c,[self.send()])
        self.assertIsNone(wake.claim(self.b))
        self.send()
        self.b.db.execute('UPDATE wake_control SET paused=1')
        self.assertIsNone(wake.claim(self.b))
        self.b.db.execute('UPDATE wake_control SET paused=0')
        self.b.db.execute("UPDATE groups SET status='archived'")
        self.assertIsNone(wake.claim(self.b))

    def test_failure_blocks_replay(self):
        self.send()
        def timeout(*args):
            raise TimeoutError()
        self.assertEqual(wake.tick(self.b,timeout)['result'],'unknown')
        self.b.db.execute('UPDATE wake_rules SET remaining=3,next_at=0')
        self.send()
        self.assertIsNone(wake.claim(self.b))

    def test_parallel(self):
        self.send()
        with self.subTest():
            other = wake.Bridge(self.b.home)
            self.addCleanup(other.close)
            self.assertTrue(wake.claim(self.b))
            self.assertIsNone(wake.claim(other))

    def test_project_requires_ready_and_kickoff(self):
        b = self.b
        gid = b.create(self.a,'项目',mode='project',roles=['Coding'])['id']
        b.join(self.c,gid,role='Coding')
        wake.bind(b,gid,self.c,self.a,self.sid,b.home,2,10)
        b.send(self.a,gid,'测试',self.c,'task')
        b.checkpoint(self.c,gid,'waiting_peer','准备','等候')
        self.assertIsNone(wake.claim(b))
        b.db.execute("UPDATE projects SET phase='working'")
        self.assertIsNone(wake.claim(b))
        b.db.execute("UPDATE roster SET ready_at=1")
        self.assertEqual(wake.claim(b)['gid'],gid)

    def test_expiry_busy_and_revoke(self):
        self.send()
        db = self.b.db
        db.execute("UPDATE member_runtime SET state='working'")
        self.assertIsNone(wake.claim(self.b))
        db.execute("UPDATE member_runtime SET state='waiting_peer'")
        db.execute('UPDATE wake_rules SET expires=0')
        self.assertIsNone(wake.claim(self.b))
        db.execute('DELETE FROM wake_rules')
        self.assertIsNone(wake.claim(self.b))

    def test_id(self):
        with self.assertRaises(ValueError):
            wake.bind(self.b,self.g,self.c,self.a,'--last',Path.cwd(),2,20)
