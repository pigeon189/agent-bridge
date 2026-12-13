import unittest
from unittest.mock import patch
from uuid import uuid4
import candidates
import wake


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.choice = dict(provider='demo', model='v-fast', effort='max')

    def test_distinct_model_ids_and_secret_filter(self):
        source = dict(providerConfigRules=dict(providerRules=[dict(providerId='demo',
            config=dict(modelOrder=['v','v-fast','v-ultra'],access='PRIVATE'))]),
            modelConfigRules=dict(providerModelRules=[dict(providerId='demo',modelId='v-fast',
            config=dict(optionSpecs=dict(reasoningLevel=dict(values=['low','max']))))]))
        catalog = candidates.zcatalog(source)
        self.assertNotIn('PRIVATE',str(catalog))
        with patch.object(candidates,'catalog',return_value=catalog):
            candidates.validate('zcode',self.choice)
            for wrong in ('v','v-ultra','missing'):
                with self.assertRaises(ValueError):
                    candidates.validate('zcode',dict(self.choice,model=wrong))

    def test_refuse_mismatch(self):
        snap = dict(session=dict(model=candidates.selection(self.choice)),
                    settings=dict(thoughtLevel=dict(current='max')))
        candidates.verify(snap,self.choice)
        for key in self.choice:
            with self.assertRaises(ValueError):
                candidates.verify(snap,dict(self.choice,**{key:'different'}))

    def test_managed_dsh_overlay(self):
        for sid in (None, 'session-'+str(uuid4())):
            row = dict(client='dsh',sid=sid,provider='managed',model='default',effort='')
            candidates.validate('dsh',row)
            cmd,_ = wake.command(row,'-',None)
            index = cmd.index('headless')
            self.assertEqual(cmd[index+1:index+3],['--patch',str(wake.HERE/'dsh-managed.yml')])
            self.assertIn('read-only',cmd)
            self.assertEqual('--session-id' in cmd,bool(sid))
            for provider in (None,'headless'):
                original,_ = wake.command(dict(row,provider=provider),'-',None)
                self.assertNotIn('--patch',original)

    def test_managed_overlay_contains_only_three_switches(self):
        text = (wake.HERE/'dsh-managed.yml').read_text(encoding='utf8')
        self.assertEqual(text, ''.join('- id: '+name+'\n  disabled: false\n'
                         for name in ('credentials','authorization','deepseek-account')))

    @patch('wake.shutil.which',return_value='codex')
    def test_create_and_resume(self,_):
        for client,prefix in [('codex',''),('dsh','session-')]:
            sid = prefix+str(uuid4())
            record = dict(client=client,sid=sid)
            if client=='codex':
                record.update(self.choice)
            cmd,_ = wake.command(record,'-',None)
            self.assertIn(sid,cmd)
            new,_ = wake.command(dict(record,sid=None),'-',None)
            self.assertNotIn('resume',new)
            self.assertNotIn('--session-id',new)
            if client=='codex':
                self.assertIn('v-fast',new)
                self.assertIn('model_reasoning_effort="max"',new)
