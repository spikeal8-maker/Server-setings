"""Install explicitly locked public pure Python wheels into an offline VM101 job.

Build and test commands should inherit PYTHONPATH=/tmp/pythonlibs. Include
every dependency in requirements.lock. No resolver, sdists, script wrappers,
.data relocations, or native extensions. Unzip only in the isolated container.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
import urllib.request as web

CACHE = Path('/var/cache/asa-cycle/wheels')
LOCK_MAX = 16384
WHEEL_MAX = 12 * 1024**2
JOB_MAX = 48 * 1024**2
UNPACK_MAX = 144 * 1024**2
CACHE_MAX = 384 * 1024**2
LINE = re.compile(r'([A-Za-z0-9][A-Za-z0-9._-]{0,78}[A-Za-z0-9]|[A-Za-z0-9])=='
                  r'([0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?(?:\.post[0-9]+)?(?:\.dev[0-9]+)?)'
                  r'[ \t]+--hash=sha256:([a-fA-F0-9]{64})')


def require(ok):
    if not ok:
        raise ValueError('wheel policy or integrity error')


def normalize(name):
    return re.sub('[-_.]+','-',name).lower()


def parse(data):
    require(len(data)<=LOCK_MAX)
    pins={}
    for line in data.decode('ascii').splitlines():
        line=line.strip()
        if not line or line.startswith('#'):
            continue
        match=LINE.fullmatch(line)
        require(match)
        name,version,digest=match.groups()
        name=normalize(name)
        require(len(version)<=48 and len(pins)<32 and name not in pins)
        pins[name]=(version,digest.lower())
    require(pins)
    return pins


class NoRedirect(web.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def fetch(url,limit,tick):
    tick()
    opener=web.build_opener(web.ProxyHandler({}),NoRedirect())
    req=web.Request(url,headers={'Accept-Encoding':'identity','User-Agent':'VM101-wheel-lock/1'})
    end=time.monotonic()+45
    with opener.open(req,timeout=10) as r:
        require(r.status==200 and int(r.headers.get('Content-Length',0))<=limit)
        data=bytearray()
        while True:
            tick()
            require(time.monotonic()<end)
            chunk=r.read1(min(65536,limit+1-len(data)))
            if not chunk:
                return bytes(data)
            data.extend(chunk)
            require(len(data)<=limit)


def download(name,version,digest,limit,tick):
    data=json.loads(fetch(f'https://pypi.org/pypi/{name}/{version}/json',2*1024**2,tick))
    require(normalize(data['info']['name'])==name and data['info']['version']==version)
    for entry in data['urls']:
        if entry['digests']['sha256']!=digest:
            continue
        require(entry['packagetype']=='bdist_wheel' and entry.get('yanked') is False)
        filename=entry['filename']
        match=re.fullmatch(r'([A-Za-z0-9_.]+)-'+re.escape(version)+
                           r'(?:-[0-9][A-Za-z0-9_]*)?-py3-none-any\.whl',filename)
        require(match and normalize(match[1])==name)
        url=entry['url']
        require(re.fullmatch(r'https://files\.pythonhosted\.org/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/'
                             +re.escape(filename),url))
        require(type(entry['size']) is int and 0<entry['size']<=limit)
        wheel=fetch(url,entry['size'],tick)
        require(len(wheel)==entry['size'] and hashlib.sha256(wheel).hexdigest()==digest)
        return wheel
    raise ValueError('locked wheel missing')


def cached(path,limit):
    try:
        fd=os.open(path,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,'rb') as f:
        info=os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid==os.geteuid()
                and not info.st_mode & 0o022 and info.st_size<=limit)
        data=f.read(limit+1)
        require(len(data)<=limit and hashlib.sha256(data).hexdigest()==path.name)
        return data


def remember(path,data):
    # Readers use verified bytes in memory, so evicting an old file is safe.
    fd=os.open(CACHE,os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX)
        entries=[]
        total=len(data)
        for p in CACHE.iterdir():
            if not re.fullmatch('[a-f0-9]{64}',p.name):
                continue
            st=p.lstat()
            if stat.S_ISREG(st.st_mode):
                entries.append((st.st_mtime_ns,p,st.st_size))
                total+=st.st_size
        for n,(_,p,size) in enumerate(sorted(entries)):
            if total<=CACHE_MAX and len(entries)-n<1024:
                break
            p.unlink()
            total-=size
        with tempfile.NamedTemporaryFile(dir=CACHE,delete=False) as tmp:
            try:
                tmp.write(data)
                tmp.flush()
                os.replace(tmp.name,path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    finally:
        os.close(fd)


# Passed as a constant argument to python3 -I -S in the non-root container.
# No wheel code, package metadata parser or decompressor runs on VM101 itself.
UNPACK=r"""
import hashlib,io,os,re,shutil,stat,sys,zipfile
from email.parser import BytesParser
from pathlib import Path
def check(ok):
    if not ok: raise ValueError('unsupported wheel')
name,version,digest,limit=sys.argv[1:]
raw=sys.stdin.buffer.read(12*1024**2+1)
check(hashlib.sha256(raw).hexdigest()==digest)
root=Path('/tmp/pythonlibs')
root.mkdir(mode=0o700,exist_ok=True)
check(not root.is_symlink())
norm=lambda n: re.sub('[-_.]+','-',n).lower()
with zipfile.ZipFile(io.BytesIO(raw)) as z:
    items=z.infolist()
    check(0<len(items)<=6000)
    size=sum(i.file_size for i in items)
    check(0<size<=int(limit))
    for i in items:
        path=i.filename
        parts=path.removesuffix('/').split('/')
        check(len(path)<=512 and len(parts)<=48 and i.orig_filename==path)
        check(not any(p in ('','.','..') for p in parts) and '\\' not in path and ':' not in path)
        check(not parts[0].endswith('.data') and not path.lower().endswith(('.so','.pyd','.dylib','.dll','.pth','.pyc')))
        check(stat.S_IFMT(i.external_attr>>16) in (0,stat.S_IFREG,stat.S_IFDIR))
        check(i.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED) and not i.flag_bits & 1)
    dirs={i.filename.split('/')[0] for i in items if i.filename.split('/')[0].endswith('.dist-info')}
    check(len(dirs)==1)
    dist=dirs.pop()
    d,v=dist[:-10].rsplit('-',1)
    check(norm(d)==name and v==version)
    def headers(f):
        i=z.getinfo(dist+'/'+f)
        check(i.file_size<=512*1024)
        return BytesParser().parsebytes(z.read(i),headersonly=True)
    w=headers('WHEEL')
    check(w.get('Root-Is-Purelib','').lower()=='true' and w.get_all('Tag')==['py3-none-any'])
    m=headers('METADATA')
    check(norm(m['Name'])==name and m['Version']==version)
    for i in items:
        if i.is_dir(): continue
        target=root/i.filename
        target.parent.mkdir(parents=True,exist_ok=True)
        check(target.resolve().is_relative_to(root))
        with z.open(i) as src,target.open('xb') as dst:
            shutil.copyfileobj(src,dst,65536)
    print(size)
"""


def install(shell,command,prefix,job,tick):
    """Match worker.cycle callbacks. No host files from the job are executed."""
    lock=shell('test -f /tmp/src/requirements.lock && test ! -L /tmp/src/requirements.lock || exit 1\n'
               f'head -c {LOCK_MAX+1} /tmp/src/requirements.lock',
               binary=True,limit=LOCK_MAX+1,seconds=8)
    pins=parse(lock)
    CACHE.mkdir(mode=0o700,parents=True,exist_ok=True)
    st=CACHE.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid==os.geteuid() and not st.st_mode & 0o022)
    total=unpacked=hits=0
    for name,(version,digest) in pins.items():
        tick()
        limit=min(WHEEL_MAX,JOB_MAX-total)
        require(limit>0 and unpacked<UNPACK_MAX)
        path=CACHE/digest
        data=cached(path,limit)
        hit=data is not None
        if not hit:
            data=download(name,version,digest,limit,tick)
        result=command(prefix+['python3','-I','-S','-c',UNPACK,name,version,digest,
                               str(UNPACK_MAX-unpacked)],data,binary=True,limit=64,seconds=25)
        size=int(result.strip())
        require(0<size<=UNPACK_MAX-unpacked)
        if not hit:
            remember(path,data)
        total+=len(data)
        unpacked+=size
        hits+=int(hit)
    return dict(count=len(pins),cache_hits=hits,bytes=total,unpacked_bytes=unpacked)
