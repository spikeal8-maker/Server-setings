import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

root = Path(__file__).resolve().parents[1] / 'scripts/vm101/cycle'
spec = importlib.util.spec_from_file_location('vm101_queue_api', root / 'api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

class Cycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        api.ROOT = Path(tmp.name)
        api.JOBS = api.ROOT/'jobs'
        api.JOBS.mkdir()
        (api.ROOT/'agents').mkdir()
        for key,name,role in [('a','first','run'),('b','second','run'),('c','audit','read')]:
            api.save(api.ROOT/'agents'/api.sha(key*48),dict(name=name,role=role))
        self.config = json.loads((root/'pipeline.json').read_text())
    def test_isolation(self):
        for key in ('','c'*48,'d'*48):
            with self.assertRaises(ValueError):
                api.api('project_submit',dict(self.config,agent_key=key))
        j = api.api('project_submit',dict(self.config,agent_key='a'*48))
        for key in ('b','c'):
            with self.assertRaises(ValueError):
                api.api('project_cancel',dict(j,agent_key=key*48))
        self.assertTrue(api.api('project_cancel',dict(j,agent_key='a'*48))['cancel_requested'])
        with self.assertRaises(ValueError):
            api.api('project_artifact',dict(j,agent_key='a'*48,file='../state.json'))
    def test_input(self):
        for bad in [dict(repo='../etc'),dict(ref='a/../b'),dict(services=['host']),dict(preview=1801),dict(port=22),dict(timeout=3000)]:
            with self.assertRaises(ValueError):
                api.submit(dict(self.config,**bad),'test')
    def test_bounds(self):
        for _ in range(16):
            api.submit(self.config,'test')
        with self.assertRaises(ValueError):
            api.submit(self.config,'test')
        self.assertEqual(api.api('project_capacity',{})['queued'],16)

    def test_details(self):
        a=dict(agent_key='a'*48)
        b=dict(agent_key='b'*48)
        x=api.api('project_submit',dict(a,**self.config))
        y=api.api('project_submit',dict(a,**self.config))
        self.assertEqual(len(api.api('project_queue',a)['jobs']),2)
        self.assertFalse(api.api('project_history',b)['jobs'])
        self.assertNotIn(x['job_handle'],str(api.api('project_history',a)))
        self.assertEqual(len(api.api('project_compare',dict(a,**x,other_handle=y['job_handle']))['runs']),2)
        with self.assertRaises(KeyError):
            api.api('project_cleanup',dict(b,**x))
        with self.assertRaises(ValueError):
            api.api('project_history',{})
        self.assertFalse(api.api('project_repositories',a)['private'])
        (api.ROOT/'gitkeys').mkdir()
        (api.ROOT/'gitkeys'/'demo').touch()
        api.save(api.ROOT/'private.json',dict(first=['demo','../bad']))
        self.assertEqual(api.api('project_repositories',a)['private'],['demo'])
        self.assertFalse(api.api('project_repositories',b)['private'])

        private=api.submit(dict(repo='demo'),'first')
        self.assertTrue(api.api('project_status',dict(a,**private))['private'])
        with self.assertRaises(ValueError):
            api.api('project_status',dict(private,agent_key='c'*48))
        api.save(api.ROOT/'private.json',{})
        with self.assertRaises(ValueError):
            api.api('project_status',dict(a,**private))

    def test_snapshot(self):
        import gzip,base64,hashlib
        data=gzip.compress(b'unit')
        req=dict(repo='sample',agent_key='a'*48,ref='1'*40,snapshot_sha256=hashlib.sha256(data).hexdigest(),snapshot_b64=base64.b64encode(data).decode())
        for patch in [dict(ref='main'),dict(snapshot_sha256='0'*64),dict(preview=60)]:
            with self.assertRaises(ValueError):
                api.api('project_submit',dict(req,**patch))
        job=api.api('project_submit',req)
        self.assertEqual((api.JOBS/job['id']/'src.tgz').read_bytes(),data)
        with self.assertRaises(ValueError):
            api.api('project_status',dict(job,agent_key='c'*48))
