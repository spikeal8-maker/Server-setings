"""Offline checks for trusted pull request scheduling."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts/vm101/cycle"))
import pr_ci as ci


def row(n=1, repo='sample'):
    r = dict(id=102,full_name=ci.OWNER+'/'+repo,private=False)
    return dict(number=n,state='open',draft=False,user=dict(type='User',login='maintainer'),
                head=dict(repo=r.copy(),sha='%040x'%n),base=dict(repo=r.copy(),ref='main'),
                title='ignored',body='ignored',test='must not run')


class PR(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.jobs=self.root/'jobs'
        self.jobs.mkdir()
        self.folder=self.root/'pr-ci'
        self.folder.mkdir()
        before=patch.multiple(ci.api,ROOT=self.root,JOBS=self.jobs)
        before.start()
        self.addCleanup(before.stop)
        self.config=dict(repos={'sample':dict(base='main',authors=['maintainer'],job=dict(profile='python'))})
        self.network=patch.object(ci,'github')
        self.http=self.network.start()
        self.addCleanup(self.network.stop)
        self.http.return_value=[row()]

    def poll(self):
        return ci.run(self.config,self.folder,apply=True,token='dummy' if self.config.get('report') else None)

    def test_new_work_only(self):
        self.config['max_age_hours']=24
        self.http.return_value=[row(1),dict(row(2),updated_at='2026-01-01T04:30:00Z'),
          dict(row(3),updated_at='2026-01-02T18:29:00Z'),dict(row(4),updated_at='invalid')]
        with patch.object(ci.time,'time',return_value=ci.datetime.fromisoformat('2026-01-02T18:30:00+00:00').timestamp()):
            self.poll()
        self.assertEqual([s['ref'] for d,s in ci.api.states()],[row(3)['head']['sha']])
    def test_rotation_and_failed_page(self):
        self.config['repos']['sample2']=self.config['repos']['sample']
        self.config['max_pages']=1
        self.http.side_effect=[TimeoutError(), [row(3,'sample2')], [row(4)]]
        self.assertEqual(self.poll(),1)
        self.assertEqual(self.poll(),0)
        self.assertEqual(self.poll(),0)
        self.assertEqual(sorted(s['repo'] for _,s in ci.api.states()),['sample','sample2'])

    def test_denials(self):
        p=self.config['repos']['sample']
        self.assertTrue(ci.eligible('sample',p,row()))
        for key,bad in [('draft',True),('state','closed'),('head',None),('user',dict(login='other',type='User'))]:
            self.assertFalse(ci.eligible('sample',p,dict(row(),**{key:bad})))
        for key,bad in [('private',True),('full_name','fork/sample'),('id',999)]:
            r=row()
            r['head']['repo'][key]=bad
            self.assertFalse(ci.eligible('sample',p,r))
        r=row()
        r['head']['sha']='abc123'
        self.assertFalse(ci.eligible('sample',p,r))
        for field in ('repo','ref','build','test','start','preview','agent_key','snapshot_b64'):
            with self.assertRaises(ValueError):
                ci.validate(dict(repos={'sample':dict(p,job=dict(p['job'],**{field:'x'}))}))
        ci.api.save(self.root/'private.json',{ci.BOT:['sample']})
        with self.assertRaises(ValueError):
            self.poll()
        self.http.assert_not_called()

    def test_plan_is_read_only(self):
        ci.run(self.config,self.root/'absent',fixture={'sample':[row()]})
        self.http.assert_not_called()
        self.assertFalse((self.root/'absent').exists())
        self.assertEqual(list(ci.api.states()),[])
        with self.assertRaises(ValueError):
            ci.run(self.config,self.folder,apply=True,fixture={'sample':[row()]})

    def test_pin_and_crash_recovery(self):
        self.poll()
        self.poll()
        [(path,s)]=list(ci.api.states())
        self.assertEqual(s['ref'],row()['head']['sha'])
        self.assertEqual(ci.api.read(path/'config.json').get('test',''),'')
        ledger=self.folder/'ledger.json'
        self.assertNotIn('job_handle',ledger.read_text())
        ledger.unlink()
        self.poll()
        self.assertEqual(len(list(ci.api.states())),1)
        self.http.return_value=[dict(row(3),number=1)]
        self.poll()
        self.assertEqual(len(list(ci.api.states())),2)

    def test_retry_page_and_quota(self):
        with patch.object(ci.api,'submit',side_effect=ValueError('queue full')):
            self.poll()
        self.http.return_value=[row(i) for i in range(1,4)]
        self.poll()
        self.assertEqual(len(list(ci.api.states())),2)
        self.poll()
        self.assertEqual(len(list(ci.api.states())),3)
        self.http.return_value=[dict(row(),draft=True)]*100
        self.poll()
        self.http.return_value=[row(104)]
        self.poll()
        self.assertTrue(self.http.call_args.args[0].endswith('&page=2'))
        self.assertEqual(len(list(ci.api.states())),4)

    def test_status_exact_sha_and_cleanup(self):
        self.config['report']=True
        self.poll()
        [(p,s)]=list(ci.api.states())
        s.update(sha=s['ref'],state='passed',clean=False)
        ci.api.save(p/'state.json',s)
        with patch.object(ci,'publish') as publish:
            self.poll()
            publish.assert_not_called()
            s['clean']=True
            ci.api.save(p/'state.json',s)
            self.poll()
            self.poll()
            publish.assert_called_once_with('sample',s['ref'],'success','dummy',False)
        self.http.assert_called_with('sample/pulls?state=open&sort=updated&direction=desc&per_page=100&page=1')

    def test_wrong_sha(self):
        self.config['report']=True
        self.poll()
        [(p,s)]=list(ci.api.states())
        s.update(sha='b'*40,state='passed',clean=True)
        ci.api.save(p/'state.json',s)
        with patch.object(ci,'publish') as publish:
            self.poll()
            publish.assert_not_called()

    def test_retry_status_after_timeout(self):
        self.config['report']=True
        self.poll()
        [(p,s)]=list(ci.api.states())
        s.update(sha=s['ref'],state='failed',clean=True)
        ci.api.save(p/'state.json',s)
        with patch.object(ci,'publish',side_effect=TimeoutError()):
            self.assertEqual(self.poll(),1)
        self.http.side_effect=[[dict(context=ci.CONTEXT,state='failure')],[row()]]
        self.http.reset_mock()
        self.assertEqual(self.poll(),0)
        self.assertEqual(self.http.call_count,2)
        self.assertTrue(self.http.call_args_list[0].args[0].endswith('/statuses?per_page=100'))
        self.assertNotIn('dummy',(self.folder/'ledger.json').read_text())


if __name__=='__main__':
    unittest.main()
