import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import guide


class GuideTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for ctx in [patch.object(Path,'home',return_value=self.root),
                    patch.dict(os.environ,{'CODEX_HOME':str(self.root/'.codex')}),
                    patch('guide.shutil.which',return_value=None)]:
            ctx.start()
            self.addCleanup(ctx.stop)
        self.cfg = self.root/'.zcode/cli/config.json'
        self.cfg.parent.mkdir(parents=True)
        self.cfg.write_bytes(b'{"other":true}')
        self.toml = self.root/'.codex/config.toml'
        self.toml.parent.mkdir()
        self.toml.write_bytes(b'# keep\n')
        self.targets = ['codex','zcode']

    def test_discovery_and_preview(self):
        self.assertEqual(guide.survey()['choices'],self.targets)
        self.assertEqual(len(guide.survey()['questions']),2)
        guide.apply('install',self.targets,'auto',preview=True)
        self.assertFalse(guide.skill('codex').exists())
        self.assertFalse((self.root/'.agent-bridge-setup').exists())

    def test_selection_required(self):
        for targets, mode in [([], 'auto'),(['dsh'],'manual'),(self.targets,None)]:
            with self.assertRaises(ValueError):
                guide.apply('install',targets,mode)
        with self.assertRaises(ValueError):
            guide.apply('install',['codex'],'desktop',mcp=['zcode'])

    def test_manual_cannot_launch(self):
        guide.apply('install',['codex'],'manual')
        self.assertFalse(guide.skill('zcode').exists())
        cmd = [sys.executable,str(guide.skill('codex')/'scripts/wake.py'),'new','demo','--cwd',str(self.root),'--probe']
        p = subprocess.run(cmd,capture_output=True,timeout=10)
        self.assertNotEqual(p.returncode,0)
        self.assertIn('--mode',p.stderr.decode())
        self.assertFalse((self.root/'.agent-bridge').exists())

    def test_repeat_repair_upgrade(self):
        guide.apply('install',self.targets,'background')
        self.assertEqual(guide.apply('install',self.targets,'background')['changes'],0)
        p = guide.skill('zcode')/'SKILL.md'
        p.unlink()
        self.assertIn('SKILL.md',guide.inspect('zcode')['issues'])
        guide.apply('repair',self.targets)
        self.assertTrue(p.exists())
        guide.apply('upgrade',self.targets)
        self.assertEqual(guide.inspect('zcode')['mode'],'background')
        self.assertEqual(guide.inspect('zcode')['home'],guide.inspect('codex')['home'])

    @unittest.skipIf(sys.version_info<(3,11),'需要 tomllib')
    def test_mcp_roundtrip(self):
        guide.apply('install',self.targets,'desktop',mcp=self.targets)
        for c in self.targets:
            self.assertEqual(guide.config(c)[2]['args'][-1],'serve')
        doc = guide.read(self.cfg)
        doc['extra'] = 3
        self.cfg.write_bytes(guide.encode(doc))
        guide.apply('uninstall',self.targets)
        self.assertEqual(self.toml.read_bytes(),b'# keep\n')
        self.assertEqual(guide.read(self.cfg)['extra'],3)
        self.assertIsNone(guide.config('zcode')[2])

    def test_preexisting_mcp_preserved(self):
        old = b'{"mcp":{"servers":{"agent-bridge":{"command":"mine"}}}}'
        self.cfg.write_bytes(old)
        guide.apply('install',['zcode'],'auto',mcp=['zcode'])
        guide.apply('uninstall',['zcode'])
        self.assertEqual(self.cfg.read_bytes(),old)

    def test_preflight(self):
        guide.apply('install',['zcode'],'desktop')
        p = guide.skill('zcode')/'SKILL.md'
        p.write_bytes(b'mine')
        with self.assertRaises(ValueError):
            guide.apply('install',self.targets,'manual')
        self.assertFalse(guide.skill('codex').exists())
        self.assertEqual(p.read_bytes(),b'mine')

    def test_rollback(self):
        original = guide.atomic
        def fail(p,data):
            if p.name=='SKILL.md':
                raise OSError('simulated')
            original(p,data)
        with patch.object(guide,'atomic',side_effect=fail), self.assertRaises(OSError):
            guide.apply('install',['zcode'],'desktop',mcp=['zcode'])
        self.assertEqual(self.cfg.read_bytes(),b'{"other":true}')
        self.assertFalse((guide.skill('zcode')/'local.json').exists())

    def test_intro(self):
        for opt,expected in [([], 'pending'),(['--set','done'],'done'),([],'done'),(['--set','reset'],'reset')]:
            with patch.object(sys,'argv',['guide','intro','--home',str(self.root),*opt]):
                self.assertEqual(guide.main()['state'],expected)

    def test_uninstall_protects_history(self):
        guide.apply('install',self.targets,'desktop')
        home = Path(guide.inspect('codex')['home'])
        home.mkdir()
        (home/'history').touch()
        extra = guide.skill('codex')/'my-file'
        extra.touch()
        guide.apply('uninstall',['codex'])
        self.assertTrue(extra.exists() and (home/'history').exists())
        self.assertTrue(guide.inspect('zcode')['installed'])

    def test_offline_handshake(self):
        guide.apply('install',['zcode'],'manual')
        self.assertTrue(guide.loopback('zcode'))
        self.assertFalse((self.root/'.agent-bridge').exists())
