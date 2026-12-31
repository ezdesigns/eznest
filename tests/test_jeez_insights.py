"""Offline only. No live accounts, jobs or calls to OUTPUT."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import jeez_insights as j


class InsightsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, {'EZ_NEST_INSIGHTS':'1'}, clear=True))
        self.profile = dict(materials=['vinyl'], equipment='printCut', interest='both', team='solo', width='54to63')
        self.sent = []

    def save(self, usage, profile=None):
        return j.configure(self.root, dict(diagnostics=usage, profile=profile))

    def send(self, packet):
        self.sent.append(packet)
        return {'saved':True}

    def flush(self):
        j.flush(self.root,lambda:False,self.send)

    def test_opt_in_and_revoke(self):
        j.record(self.root,'imports')
        self.assertFalse(j.path(self.root).exists())
        self.save(True)
        j.record(self.root,'reviews')
        self.flush()
        self.assertEqual(self.sent[0]['counts']['imports'],0)
        j.record(self.root,'layouts')
        self.save(False)
        self.save(True)
        self.flush()
        self.assertEqual(len(self.sent),1)
        j.record(self.root,'exports')
        self.flush()
        self.assertNotEqual(self.sent[0]['installation'],self.sent[1]['installation'])

    def test_separate_ids_and_independent_retries(self):
        self.save(True,self.profile)
        j.record(self.root,'under5s','imports')
        def fail_profile(payload):
            if payload['kind']=='capabilities':
                raise TimeoutError()
            return self.send(payload)
        j.flush(self.root,lambda:False,fail_profile)
        self.assertEqual(j.status(self.root)['pending'],1)
        self.flush()
        self.flush()
        self.assertEqual(len(self.sent),2)
        self.assertNotEqual(self.sent[0]['installation'],self.sent[1]['installation'])

    def test_expiry_and_restrictions(self):
        self.save(True)
        with patch.object(j,'today',return_value='2001-01-01'):
            j.record(self.root,'imports')
        j.record(self.root,'filename.ai')
        self.flush()
        self.assertEqual(self.sent,[])
        with self.assertRaises(ValueError):
            self.save(True,dict(self.profile,customer='hidden'))
        j.record(self.root,'exports')
        with patch.dict(os.environ,{'EZ_NEST_OUTPUT_UPLOADS':'0'}):
            self.flush()
        self.assertEqual(self.sent,[])
        self.flush()
        self.assertEqual(self.sent[0]['counts']['exports'],1)
