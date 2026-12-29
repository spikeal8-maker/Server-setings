import json,re,time,shutil
from pathlib import Path

def allowed(root,who):
    policy=Path('/etc/asa-cycle-policy.json') if root==Path('/var/lib/asa-cycle') else root/'private.json'
    if not policy.exists():return []
    names=json.loads(policy.read_bytes()).get(who,[])
    return [n for n in names if re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,80}',n)]

def describe(root,m,a,who,entries,done):
    now=int(time.time())
    def elapsed(s):
        return s.get('finished',now)-s['started'] if 'started' in s else None
    own=[s for _,s in entries if s['owner']==who]
    if m=='project_repositories':
        return dict(public='spikeal8-maker',private=allowed(root,who))
    if m=='project_profiles':
        return dict(asa_lab='asa-lab (exclusive)',modes=['unit','api','web'],presets=sorted(json.loads(Path(__file__).with_name('presets.json').read_bytes())),profiles=dict(static='HTTP',node='npm run build --if-present, npm test --if-present, npm start',python='unittest discover, http.server',football='bundle.cjs, test.cjs, worker/preview.mjs'),services=['postgres','redis','minio'],network='offline',npm='locked sha512 only, ignore install scripts')
    if m=='project_health':
        return dict(worker=json.loads((root/'health.json').read_bytes()),free_bytes=shutil.disk_usage(root).free,reserve_bytes=10*1024**3)
    if m=='project_queue':
        pending=sorted((s for _,s in entries if s['state'] not in done),key=lambda s:(s['state']!='running',s['queued'],s['id']))
        return dict(total=len(pending),jobs=[dict(position=i,id=s['id'],state=s['state']) for i,s in enumerate(pending,1) if s['owner']==who])
    if m=='project_history':
        return dict(jobs=[{k:s.get(k) for k in ('id','repo','sha','queued','state','clean')} for s in sorted(own,key=lambda x:x['queued'],reverse=True)[:30]])
    if m=='project_statistics':
        times=[elapsed(s) for s in own if s.get('started') and s.get('finished')]
        return dict(count=len(own),outcomes={k:sum(s['state']==k for s in own) for k in done},mean_seconds=sum(times)/len(times) if times else None)
    lookup={path.name:(path,s) for path,s in entries if s['owner']==who}
    def get(h):
        import hashlib
        if not re.fullmatch('[0-9a-f]{48}',h):raise ValueError('invalid handle')
        return lookup[hashlib.sha256(h.encode()).hexdigest()[:24]]
    job,s=get(a['job_handle'])
    if m=='project_logs':
        n=a['lines']
        if type(n)!=int or not 1<=n<=200:raise ValueError('invalid line count')
        with (job/'log.txt').open('rb') as f:
            f.seek(max(0,f.seek(0,2)-48000))
            return dict(lines=f.read().decode(errors='replace').splitlines()[-n:])
    if m=='project_timeline':
        steps=list(s.get('timeline',{}).items())+[('end',s.get('finished',now))]
        return dict(seconds={k:steps[i+1][1]-v for i,(k,v) in enumerate(steps[:-1])})
    if m=='project_checks':return {k:s.get(k) for k in ('state','phase','ready','screens','http_ms','reason','clean','load','visual','acceptance','vitest','github_only','rls')}
    if m=='project_preview':
        left=max(0,s.get('expires',0)-now) if s['state']=='running' else 0
        return dict(seconds=left,port=s.get('preview_port') if left else None,bind='127.0.0.1',url=s.get('preview_url') if left else None)
    if m=='project_cleanup':
        return dict(clean=s.get('clean'),files=sorted(p.name for p in job.iterdir()),expires=s['finished']+14*86400 if s.get('finished') else None)
    if m=='project_compare':
        _,other=get(a['other_handle'])
        if other['repo']!=s['repo']:raise ValueError('different projects')
        return dict(runs=[dict(sha=x.get('sha'),state=x['state'],seconds=elapsed(x),http_ms=x.get('http_ms'),load=x.get('load'),visual=x.get('visual')) for x in (s,other)])
    raise ValueError('unknown method')
