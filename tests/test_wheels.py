"""Offline regression tests, entirely synthetic package and index."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock,patch
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts/vm101/cycle"))
import wheels as w


def build(path='test_pkg/__init__.py',tag='py3-none-any'):
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('test_pkg-1.0.dist-info/WHEEL',f'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: {tag}\n')
        z.writestr('test_pkg-1.0.dist-info/METADATA','Name: Test-Pkg\nVersion: 1.0\n')
        z.writestr(path,'raise RuntimeError("never imported")')
    return buf.getvalue()


class Wheels(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        cache=patch.object(w,'CACHE',self.root/'cache')
        cache.start()
        self.addCleanup(cache.stop)
        self.wheel=build()
        self.sha=hashlib.sha256(self.wheel).hexdigest()
        self.lock=f'Test_Pkg==1.0 --hash=sha256:{self.sha}\n'.encode()
        self.file='test_pkg-1.0-py3-none-any.whl'
        self.url='https://files.pythonhosted.org/packages/aa/bb/'+'f'*60+'/'+self.file
        self.entry=dict(size=len(self.wheel),url=self.url,yanked=False,filename=self.file,
                        packagetype='bdist_wheel',digests=dict(sha256=self.sha))
        self.meta=dict(info=dict(name='test-pkg',version='1.0'),urls=[self.entry])

    def test_strict_pins(self):
        self.assertEqual(w.parse(b'# lock\n\n'+self.lock),{'test-pkg':('1.0',self.sha)})
        for bad in [self.lock*2,b'',b'pkg==1',b'--extra-index-url file://foo',b'x >= 2',
                    self.lock.replace(b'1.0',b'*'),self.lock.replace(b'Pkg',b'P/kg'),b'X'*16385]:
            with self.assertRaises(ValueError):
                w.parse(bad)

    def test_install_then_offline_from_cache(self):
        # Run only the trusted installer code here, in a fresh test directory.
        shell=Mock(return_value=self.lock)
        def command(cmd,data,**kw):
            self.assertEqual(cmd[:5],['inside','python3','-I','-S','-c'])
            dest=self.root/f'libs-{shell.call_count}'
            return subprocess.check_output([sys.executable,*cmd[2:4],'-c',
                            cmd[5].replace('/tmp/pythonlibs',str(dest)),*cmd[6:]],input=data)
        with patch.object(w,'fetch',side_effect=[json.dumps(self.meta).encode(),self.wheel]) as get:
            result=w.install(shell,command,['inside'],self.root,lambda:None)
            self.assertEqual(result['cache_hits'],0)
            self.assertEqual(get.call_args_list[0].args[0],'https://pypi.org/pypi/test-pkg/1.0/json')
            self.assertEqual(get.call_args_list[1].args[0],self.url)
            self.assertEqual(w.install(shell,command,['inside'],self.root,lambda:None)['cache_hits'],1)
            self.assertEqual(get.call_count,2)
            self.assertEqual((self.root/'libs-2/test_pkg/__init__.py').read_text(),'raise RuntimeError("never imported")')
            self.assertTrue(shell.call_args.kwargs['binary'])
            self.assertEqual(shell.call_args.kwargs['limit'],w.LOCK_MAX+1)

    def test_reject_index_errors(self):
        self.assertIsNone(w.NoRedirect().redirect_request())
        for change in (dict(url=self.url.replace('.org/','.org.example/')),dict(url=self.url+'?x=1'),
                       dict(size=w.WHEEL_MAX+1),dict(yanked=True),dict(filename='test-1-py2-none-any.whl'),
                       dict(digests=dict(sha256='f'*64)),dict(packagetype='sdist')):
            metadata=json.dumps(dict(self.meta,urls=[dict(self.entry,**change)])).encode()
            with patch.object(w,'fetch',return_value=metadata) as get, self.assertRaises(ValueError):
                w.download('test-pkg','1.0',self.sha,w.WHEEL_MAX,lambda:None)
            self.assertEqual(get.call_count,1)

    def test_bad_content_and_cache(self):
        with patch.object(w,'fetch',side_effect=[json.dumps(self.meta).encode(),b'x'*len(self.wheel)]):
            with self.assertRaises(ValueError):
                w.download('test-pkg','1.0',self.sha,w.WHEEL_MAX,lambda:None)
        path=self.root/self.sha
        path.write_bytes(b'wrong')
        with self.assertRaises(ValueError):
            w.cached(path,w.WHEEL_MAX)
        path.unlink()
        path.symlink_to(self.root/'does-not-exist')
        with self.assertRaises(OSError):
            w.cached(path,w.WHEEL_MAX)

    def test_container_rejects_bad_archive(self):
        for data,limit in [(build('../escape'),5000),(build('a.so'),5000),
                           (build(tag='cp312-none-any'),5000),(build(),1)]:
            p=subprocess.run([sys.executable,'-I','-S','-c',w.UNPACK.replace('/tmp/pythonlibs',str(self.root/'lib')),
                              'test-pkg','1.0',hashlib.sha256(data).hexdigest(),str(limit)],input=data,capture_output=True)
            self.assertNotEqual(p.returncode,0)
        self.assertFalse((self.root/'escape').exists())

    def test_cache_size(self):
        w.CACHE.mkdir()
        (w.CACHE/'unrelated').write_text('keep')
        (w.CACHE/('1'*64)).write_bytes(b'old')
        with patch.object(w,'CACHE_MAX',len(self.wheel)):
            w.remember(w.CACHE/self.sha,self.wheel)
        self.assertEqual({p.name for p in w.CACHE.iterdir()},{self.sha,'unrelated'})


if __name__=='__main__':
    unittest.main()
