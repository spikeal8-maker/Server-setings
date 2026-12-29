"""Back up non-secret configuration and remove only explicitly disposable images."""
import os,subprocess as sp,tarfile,time,datetime,hashlib,json
from pathlib import Path
os.umask(0o077)
root=Path('/var/lib/asa-cycle')
d=Path('/var/backups/asa-cycle');d.mkdir(exist_ok=True,mode=0o700)
today=datetime.datetime.now(datetime.timezone.utc)
name=d/(today.strftime('%Y-%m-%d')+'.tar.gz')
files=[root/'images.json',Path('/usr/local/sbin/asa-cycle-agent'),Path('/usr/local/sbin/asa-cycle-client')]
files+=list(Path('/etc/systemd/system').glob('asa-cycle*.service'))+list(Path('/etc/systemd/system').glob('asa-cycle*.timer'))+[Path('/etc/systemd/system/asa-cycle.socket')]
files+=[Path('/opt/asa-test')/x for x in ('mcp.py','vm101_panel.py','definitions.py','runner.py','images.json')]
files+=list(Path('/opt/asa-test/cycle').glob('*.py'))+list(Path('/opt/asa-test/cycle').glob('*.js'))+list(Path('/opt/asa-test/cycle').glob('*.sh'))+[Path('/opt/asa-test/cycle/presets.json'),Path('/etc/asa-cycle-pr.json')]
with tarfile.open(str(name)+'.next','w:gz') as t:
    for f in files:
        if f.is_file() and not f.is_symlink():t.add(f,arcname=str(f).lstrip('/'),recursive=False)
Path(str(name)+'.next').replace(name)
with tarfile.open(name) as t:
    for m in t:
        if m.isfile():assert t.extractfile(m).read()==Path('/'+m.name).read_bytes()
print(name.name,hashlib.sha256(name.read_bytes()).hexdigest())
for f in d.glob('????-??-??.tar.gz'):
    if time.time()-f.stat().st_mtime>14*86400:f.unlink()
def docker(*args):return sp.check_output(['docker',*args],text=True,timeout=15).strip()
pinned=set(json.loads((root/'images.json').read_text()).values())
for iid in set(docker('image','ls','--no-trunc','-q','--filter','label=ru.asa.cycle.disposable=true').split())-pinned:
    raw=json.loads(docker('image','inspect',iid))[0]
    created=datetime.datetime.fromisoformat(raw['Created'].replace('Z','+00:00'))
    if (today-created).days<3 or docker('ps','-aq','--filter','ancestor='+iid):continue
    for tag in raw.get('RepoTags') or []:
        if tag.startswith('asa-cycle-job:') and docker('image','inspect','-f','{{.Id}}',tag)==iid:
            docker('image','rm','--no-prune',tag)
# Limit maintenance to this service's disposable cache and expired CI handles.
import re
for path in (root/'ci').glob('*'):
    if not path.is_file() or path.is_symlink() or not re.fullmatch('[a-z0-9_-]{1,60}',path.name):continue
    try:record=json.loads(path.read_bytes())
    except (ValueError,OSError):continue
    if isinstance(record,dict) and 'job_handle' in record and time.time()-path.stat().st_mtime>14*86400:
        # Keep the request tombstone for duplicate detection.
        path_new=path.with_suffix('.redact')
        path_new.write_text(json.dumps({k:record[k] for k in ('workflow','sha','submitted','id') if k in record}))
        path_new.replace(path)
cache=Path('/var/cache/asa-cycle/deps')
for f in cache.glob('*.tar'):
    if not f.is_symlink() and re.fullmatch('[0-9a-f]{64}.tar',f.name) and time.time()-f.stat().st_mtime>30*86400:
        f.unlink()
