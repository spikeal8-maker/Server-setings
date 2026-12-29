"""Small capability-based queue API, invoked by socket activation."""
import hashlib, json, os, re, secrets, sys, time, fcntl
from pathlib import Path
ROOT=Path('/var/lib/asa-cycle')
JOBS=ROOT/'jobs'
DONE=('passed','failed','cancelled','interrupted')
SERVICES=['postgres','redis','minio']
def save(path,data):
    temp=path.with_suffix('.'+secrets.token_hex(8))
    temp.write_text(json.dumps(data,ensure_ascii=False))
    temp.replace(path)
def read(p): return json.loads(p.read_bytes())
def sha(x): return hashlib.sha256(x.encode()).hexdigest()
def check(b):
    if not b: raise ValueError('invalid project parameters or access')
def states():
    for path in JOBS.glob('*/state.json'):
        try: yield path.parent,read(path)
        except FileNotFoundError: continue
def agent(a):
    key=a.get('agent_key','')
    if not key:return 'oauth','read'
    check(isinstance(key,str) and len(key)==48)
    record=ROOT/'agents'/sha(key)
    check(record.is_file())
    t=read(record)
    return t['name'],t['role']
def private_access(repo,who):
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from details import allowed
    return repo in allowed(ROOT,who)

def submit(a,who):
    repo=a['repo']
    check(re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]{0,80}',repo))
    ref=a.get('ref','main')
    check(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,149}',ref) and '..' not in ref)
    profile=a.get('profile','static')
    if a.get('preset'):
        check(a['preset'] is True)
        preset=read(Path(__file__).resolve().parent/'presets.json')[repo]
        a=dict(a,**preset)
        profile=a['profile']
    asa=profile=='asa-lab'
    check(not asa or repo=='asa-lab')
    check(profile in ('football','static','node','python','asa-lab'))
    services=a.get('services',[])
    check(isinstance(services,list) and len(services)<=3 and set(services)<=set(SERVICES))
    max_seconds=3600 if asa and a.get('full_tests') is True else 1200
    if asa:
        services=['postgres','redis','minio']
        a=dict(a,port=4611,timeout=a.get('timeout',max_seconds))
    cfg=dict(repo=repo,ref=ref,profile=profile,services=sorted(set(services)))
    for k,n in [('build',4096),('test',4096),('start',2048),('expect',200),('click',150),('after',240),('selector',150)]:
        v=a.get(k,'');check(isinstance(v,str) and len(v)<=n and '\x00' not in v);cfg[k]=v
    for k,default,lo,hi in [('preview',0,0,1800),('timeout',600,30,max_seconds),('port',4173,1024,65535)]:
        v=a.get(k,default);check(type(v)==int and lo<=v<=hi);cfg[k]=v
    check(type(a.get('npm_ci',False))==bool)
    cfg['npm_ci']=a.get('npm_ci',False)
    cfg['mode']=a.get('mode','web')
    check(cfg['mode'] in ('unit','api','web'))
    check(not asa or cfg['mode']=='web')
    check(cfg['mode']!='unit' or (cfg['test'].strip() and not cfg['preview']))
    cfg['probe']=a.get('probe','/health/ready' if asa else '/')
    check(re.fullmatch(r'/[A-Za-z0-9._/-]{0,150}',cfg['probe']) and '..' not in cfg['probe'] and '//' not in cfg['probe'])
    for k,default,lo,hi in [('requests',60 if asa else 0,0,200),('clients',4,1,8)]:
        v=a.get(k,default);check(type(v)==int and lo<=v<=hi);cfg[k]=v
    for k in ('wheels','pnpm','full_tests'):
        cfg[k]=a.get(k,False)
        check(type(cfg[k])==bool)
    check(not cfg['full_tests'] or asa)
    snapshot=None
    if 'snapshot_b64' in a or 'snapshot_sha256' in a:
        import base64
        check(re.fullmatch('[a-f0-9]{40}',ref) and 1<=len(a['snapshot_b64'])<=1000000)
        snapshot=base64.b64decode(a['snapshot_b64'],validate=True)
        check(snapshot.startswith(b'\x1f\x8b') and hashlib.sha256(snapshot).hexdigest()==a['snapshot_sha256'])
        cfg['snapshot_sha256']=a['snapshot_sha256']
        check(not cfg['preview'])
    with (ROOT/'queue.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        entries=list(states())
        if sum(s['state'] not in DONE for _,s in entries)>=16:raise ValueError('queue full')
        handle=secrets.token_hex(24)
        job=JOBS/sha(handle)[:24]
        record=dict(state='staging',queued=int(time.time()),owner=who,repo=repo,profile=profile,mode=cfg['mode'],ref=ref,id=job.name,private=private_access(repo,who),snapshot=snapshot is not None)
        job.mkdir(mode=0o700)
        save(job/'state.json',record)
        if snapshot is not None:(job/'src.tgz').write_bytes(snapshot)
        save(job/'config.json',cfg)
        save(job/'state.json',dict(record,state='queued'))
    return dict(job_handle=handle,id=job.name,state='queued')
def api(m,a):
    who,role=agent(a)
    if m=='project_capacity':
        alljobs=list(states())
        return dict(worker=read(ROOT/'health.json') if (ROOT/'health.json').exists() else {},active=sum(s['state']=='running' for _,s in alljobs),queued=sum(s['state']=='queued' for _,s in alljobs),exclusive_busy=any(s.get('profile')=='asa-lab' and s['state'] not in DONE for _,s in alljobs),max_active=2,max_queue=16,exclusive=['asa-lab'],agent=who,role=role)
    if m=='project_submit':
        check(role=='run')
        return submit(a,who)
    if m not in ('project_status','project_artifact','project_cancel'):
        import sys
        sys.path.insert(0,str(Path(__file__).resolve().parent))
        from details import describe
        check(who!='oauth')
        return describe(ROOT,m,a,who,[(d,s) for d,s in states() if not s.get('private') or private_access(s['repo'],who)],DONE)
    handle=a['job_handle'];check(re.fullmatch('[a-f0-9]{48}',handle))
    job=JOBS/sha(handle)[:24]
    check((job/'state.json').is_file())
    state=read(job/'state.json')
    if state.get('snapshot'):check(state['owner']==who)
    if state.get('private'):check(private_access(state['repo'],who))
    check(state['owner']==who or (who!='oauth' and role=='read' and m in ('project_status','project_artifact')))
    if m=='project_status':return state
    if m=='project_cancel':
        check(role=='run')
        if state['state'] not in DONE:(job/'cancel').touch()
        return dict(state=state['state'],cancel_requested=(job/'cancel').exists())
    if m=='project_artifact':
        f=a['file']
        check(f in ['log.txt','report.json','desktop.jpg','mobile.jpg'])
        path=job/f
        check(path.is_file())
        if f.endswith('.jpg'):
            import base64
            return dict(jpeg=base64.b64encode(path.read_bytes()).decode())
        return dict(text=path.read_text(errors='replace')[-60000:])
    raise ValueError('unknown method')
if __name__=='__main__':
    os.umask(0o077)
    try:
        req=json.loads(sys.stdin.buffer.readline(1300000))
        print(json.dumps(api(req['method'],req['args'])))
    except Exception as e: print(json.dumps({'error':str(e) if type(e)==ValueError else 'invalid request'}))
