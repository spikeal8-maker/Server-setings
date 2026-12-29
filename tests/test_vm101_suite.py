import unittest,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts/vm101/cycle'))
import api,monitor

class Suite(unittest.TestCase):
    def setUp(self):
        old=(api.ROOT,api.JOBS)
        self.addCleanup(lambda: (setattr(api,'ROOT',old[0]),setattr(api,'JOBS',old[1])))
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        api.ROOT=Path(d.name);api.JOBS=api.ROOT/'jobs';api.JOBS.mkdir()
    def test_many(self):
        for i in range(401):
            d=api.JOBS/str(i)
            d.mkdir()
            api.save(d/'state.json',dict(state='passed',clean=True))
        self.assertEqual(api.submit(dict(repo='sample'),'user')['state'],'queued')
    def test_timings(self):
        opts=dict(repo='asa-lab',profile='asa-lab')
        for full,want in [(False,1200),(True,3600)]:
            j=api.submit(dict(opts,full_tests=full),'user')
            self.assertEqual(api.read(api.JOBS/j['id']/'config.json')['timeout'],want)
            with self.assertRaises(ValueError):api.submit(dict(opts,full_tests=full,timeout=want+1),'user')
        with self.assertRaises(ValueError):api.submit(dict(repo='sample',timeout=1201),'user')
    def test_bad(self):
        for args in [dict(profile='asa-lab'),dict(probe='//host'),dict(probe='/;pwd'),dict(requests=201),dict(clients=9),dict(mode='unit')]:
            with self.assertRaises(ValueError):api.submit(dict(repo='sample',**args),'user')
    def test_alarm(self):
        self.assertTrue(monitor.issues(999,[],dict(heartbeat=0),30*1024**3))
        self.assertFalse(monitor.issues(999,[],dict(heartbeat=999),30*1024**3))
