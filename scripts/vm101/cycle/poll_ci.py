"""One-way import of a tested manifest. No GitHub token on the guest."""
import fcntl,sys,time,json,re,requests,os
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from api import ROOT,read,save,submit
REPO='spikeal8-maker/Server-setings'
def fetch(url):
    r=requests.get(url,timeout=12,allow_redirects=False)
    if r.status_code!=200:raise RuntimeError('GitHub status '+str(r.status_code))
    return r.json()
def eligible(run):
    return (run.get('event')=='push' and run.get('head_branch')=='main'
        and run.get('path')=='.github/workflows/checks.yml'
        and run['head_repository']['full_name']==REPO and run['actor']['login']=='spikeal8-maker'
        and run.get('conclusion')=='success' and re.fullmatch('[a-f0-9]{40}',run['head_sha']))
def main():
    os.umask(0o077)
    ci=ROOT/'ci';ci.mkdir(exist_ok=True)
    with (ci/'poll.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        runs=fetch('https://api.github.com/repos/'+REPO+'/actions/workflows/checks.yml/runs?branch=main&event=push&per_page=1')['workflow_runs']
        if not runs or not eligible(runs[0]):return
        run=runs[0];rev=run['head_sha']
        if (ci/'last.json').exists() and read(ci/'last.json')['sha']==rev:return
        cfg=fetch('https://raw.githubusercontent.com/'+REPO+'/'+rev+'/scripts/vm101/cycle/pipeline.json')
        if not isinstance(cfg,dict):raise ValueError('object required')
        request=cfg.pop('request')
        if not re.fullmatch('[a-z0-9_-]{1,60}',request) or set(cfg)-{'repo','ref','profile','services','click','after','selector','expect','npm_ci'}:raise ValueError('invalid manifest')
        if not re.fullmatch('[0-9a-f]{40}',cfg['ref']):raise ValueError('expected pinned ref')
        if not (ci/request).exists():
            result=submit(cfg,'github-ci')
            save(ci/request,dict(result,workflow=run['id'],sha=rev,submitted=int(time.time())))
            print('Queued',request,result['id'],flush=True)
        save(ci/'last.json',dict(sha=rev,workflow=run['id']))
if __name__=='__main__':main()
