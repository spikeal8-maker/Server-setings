"""Synthetic local repositories and mocked MCP only. Run python3 -IB test_snapshot_client.py."""
import base64
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import random
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts/vm101/cycle'))
sys.path.insert(0,str(Path(__file__).resolve().parent))
import submit_snapshot as c


class Snapshot(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)
        self.root=self.folder/'clone'
        self.root.mkdir()
        self.out=self.folder/'private.json'
        self.git('init','-q','--template=')
        self.git('remote','add','origin','git@github.com:spikeal8-maker/demo.git')
        self.src=self.root/'module/main.py'
        self.src.parent.mkdir()
        self.src.write_text('raise RuntimeError()\n')
        (self.root/'other').write_text('not selected')
        self.sha=self.commit()
        self.cli=[str(self.root),'--path','module','--preset']

    def git(self,*a):
        return c.git(self.root,*a).decode().strip()

    def commit(self):
        self.git('add','-f','.')
        self.git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid',
                 'commit','-qm','example')
        return self.git('rev-parse','HEAD')

    def test_plan_and_pin(self):
        self.src.write_text('uncommitted')
        self.git('add','.')
        (self.root/'module/other').write_text('untracked')
        with patch.object(c,'send') as send, redirect_stdout(io.StringIO()) as log:
            c.main(self.cli)
            send.assert_not_called()
        args,size=c.snapshot(self.root,self.sha,['module'])
        body=base64.b64decode(args['snapshot_b64'],validate=True)
        self.assertEqual(len(body),size)
        self.assertEqual(args['repo'],'demo')
        self.assertEqual(args['ref'],self.sha)
        self.assertEqual(json.loads(log.getvalue())['snapshot_sha256'],hashlib.sha256(body).hexdigest())
        self.assertNotIn(args['snapshot_b64'],log.getvalue())
        with tarfile.open(fileobj=io.BytesIO(body)) as tar:
            self.assertEqual([x.name for x in tar if x.isfile()],['repo/module/main.py'])
            self.assertEqual(tar.extractfile('repo/module/main.py').read(),b'raise RuntimeError()\n')
        with self.assertRaises(ValueError):
            c.main(self.cli+['--expect-sha256','0'*64])

    def test_remote(self):
        for url in ['https://user:pw@github.com/spikeal8-maker/demo',
                    'https://github.com/other/demo','git@github.com.example:spikeal8-maker/demo']:
            self.git('remote','set-url','origin',url)
            with self.assertRaises(ValueError):
                c.snapshot(self.root,self.sha,[])
        self.git('remote','set-url','origin','https://github.com/spikeal8-maker/demo')
        self.git('remote','set-url','--add','origin','https://github.com/spikeal8-maker/second')
        with self.assertRaises(ValueError):
            c.snapshot(self.root,self.sha,[])

    def test_unsafe(self):
        for name in ['.env.local','mod/.git/config','id_rsa','x.pem','mod/credentials.json',
                     '.npmrc','../a','/b',':(exclude)c','--all','keys/config']:
            with self.assertRaises(ValueError):
                c.safe_name(name)
        for text in ['-----BEGIN SYNTHETIC PRIVATE KEY-----','api_key = "example"',
                     'https://user:pw@example.invalid','ghp_'+'a'*36,'xx\0yy']:
            with self.assertRaises(ValueError):
                c.screen(text)
        (self.root/'link').symlink_to('other')
        (self.root/'.env').write_text('x')
        self.src.write_text('password="example"')
        rev=self.commit()
        for name in ['link','.env','module','missing']:
            with self.assertRaises(ValueError):
                c.snapshot(self.root,rev,[name])
        c.snapshot(self.root,rev,['other'])

    def test_transformed(self):
        (self.root/'.gitattributes').write_text('module/main.py export-subst\n')
        self.src.write_text('$Format:%H$')
        with self.assertRaisesRegex(ValueError,'transformed'):
            c.snapshot(self.root,self.commit(),['module'])

    def test_limit(self):
        self.src.write_bytes(base64.b64encode(random.Random(8).randbytes(800000)))
        with self.assertRaisesRegex(ValueError,'750000'):
            c.snapshot(self.root,self.commit(),['module'])

    def test_options(self):
        for extra in [dict(agent_key='x'),dict(ref='HEAD'),dict(snapshot_b64='x'),
                      dict(test='export PASSWORD=example'),dict(timeout=True)]:
            self.out.write_text(json.dumps(dict(profile='python',**extra)))
            with self.assertRaises(ValueError):
                c.settings(self.out)
        data=dict(profile='python',mode='unit',test='python3 -m unittest')
        self.out.write_text(json.dumps(data))
        self.assertEqual(c.settings(self.out),data)

    def test_send(self):
        handle='a'*48
        ident=hashlib.sha256(handle.encode()).hexdigest()[:24]
        payload=json.dumps(dict(job_handle=handle,id=ident,state='queued'))
        reply=dict(id=1,result=dict(isError=False,content=[dict(type='text',text=payload)]))
        args,_=c.snapshot(self.root,self.sha,['module'])
        with patch.object(subprocess,'run') as run, patch.object(c,'snapshot',return_value=(args,10)):
            run.return_value.stdout=json.dumps(reply).encode()
            with redirect_stdout(io.StringIO()) as log:
                c.main(self.cli+['--apply','--bot','tester','--result',str(self.out)])
            self.assertEqual(log.getvalue(),ident+'\n')
            cmd=run.call_args.args[0]
            self.assertIn('-oStrictHostKeyChecking=yes',cmd)
            self.assertIn('-oBatchMode=yes',cmd)
            self.assertEqual(cmd[-5:],['vm101-lan','sudo','-n',c.CLIENT,'tester'])
            params=json.loads(run.call_args.kwargs['input'])['params']
            self.assertEqual(params,dict(name='project_submit',arguments=dict(args,preset=True)))
            self.assertEqual(self.out.stat().st_mode&0o777,0o600)
            self.assertEqual(json.loads(self.out.read_text())['job_handle'],handle)
            with self.assertRaises(FileExistsError):
                c.send(args,'tester',True,self.out)
            with self.assertRaises(ValueError):
                c.send(args,'tester',True,self.root/'out')
            with self.assertRaises(ValueError):
                c.send(args,'a;id',True,self.folder/'new')
            run.assert_called_once()
            c.send(args,'tester',True,self.folder/'new')
            self.assertEqual(run.call_args.args[0],[c.CLIENT,'tester'])


if __name__=='__main__':
    unittest.main()
