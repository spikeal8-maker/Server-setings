"""Opt-in polling of trusted open public PRs. Plan unless --apply."""
import argparse
from datetime import datetime
import fcntl
import json
import os
import re
import stat
import sys
import time
import urllib.request as web
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api

OWNER = 'spikeal8-maker'
BOT = 'github-pr@vm101'  # '@' cannot occur in names issued by asa-cycle-agent.
POLICY = Path('/etc/asa-cycle-pr.json')
KEYS = {'profile','services','timeout','port','npm_ci','selector','expect','click','after'}
SHA = re.compile('[0-9a-f]{40}')
CONTEXT = 'VM101 / isolated project'


def require(ok):
    if not ok:
        raise ValueError('invalid policy, credential or response')


def validate(c):
    require(isinstance(c, dict) and not set(c)-{'repos','report','max_new','max_pages','max_age_hours'})
    require(type(c.get('report', False)) is bool)
    age=c.get('max_age_hours',0)
    require(type(age) is int and 0<=age<=720)
    for k in ('max_new', 'max_pages'):
        require(type(c.get(k, 1)) is int and 1 <= c.get(k, 1) <= 4)
    require(isinstance(c['repos'], dict) and 1 <= len(c['repos']) <= 32)
    for name,p in c['repos'].items():
        require(re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,80}', name))
        require(set(p) == {'authors','base','job'} and re.fullmatch('[A-Za-z0-9_./-]{1,100}',p['base']))
        require(isinstance(p['authors'],list) and p['authors'] and
                all(re.fullmatch('[A-Za-z0-9-]{1,39}', a) for a in p['authors']))
        job=p['job']
        require(isinstance(job,dict) and not set(job)-KEYS and
                re.fullmatch('[a-z0-9_-]{1,40}',job['profile']))
        require(type(job.get('npm_ci',False)) is bool)
        require(isinstance(job.get('services',[]),list) and len(job.get('services',[]))<=3
                and all(s in api.SERVICES for s in job.get('services',[])))
        for k,lo,hi in [('timeout',30,1200),('port',1024,65535)]:
            if k in job:
                require(type(job[k]) is int and lo<=job[k]<=hi)
        for k,n in [('selector',150),('click',150),('after',240),('expect',200)]:
            if k in job:
                require(isinstance(job[k],str) and len(job[k])<=n and '\x00' not in job[k])
    return c


def recent(row,now,hours):
    if not hours:return True
    try:
        when=datetime.fromisoformat(row['updated_at'].replace('Z','+00:00'))
        return when.tzinfo is not None and now-hours*3600<=when.timestamp()<=now+120
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,OSError):
        return False


def eligible(repo, p, row):
    try:
        full = OWNER + '/' + repo
        return (row['state']=='open' and row['draft'] is False
                and type(row['number']) is int and row['number']>0
                and row['user']['type']=='User' and row['user']['login'] in p['authors']
                and row['base']['ref']==p['base']
                and all(row[x]['repo']['full_name']==full and row[x]['repo']['private'] is False
                        for x in ('head','base'))
                and row['head']['repo']['id']==row['base']['repo']['id']
                and SHA.fullmatch(row['head']['sha']) is not None)
    except (KeyError, TypeError):
        return False


class NoRedirect(web.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def github(path, body=None, token=None):
    headers = {'User-Agent':'VM101-CI','Accept':'application/vnd.github+json'}
    if token:
        headers['Authorization'] = 'Bearer '+token
    if body is not None:
        headers['Content-Type'] = 'application/json'
    req = web.Request('https://api.github.com/repos/'+OWNER+'/'+path,
                      data=None if body is None else json.dumps(body).encode(), headers=headers)
    opener = web.build_opener(web.ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=10) as res:
        require(res.status == (200 if body is None else 201))
        data = res.read(12*1024*1024+1)
        require(len(data)<=12*1024*1024)
        return json.loads(data)


def publish(repo, rev, value, token, retry):
    if retry:
        statuses = github(repo+'/commits/'+rev+'/statuses?per_page=100', token=token)
        last = next((s for s in statuses if s['context']==CONTEXT), None)
        if last and last['state']==value:
            return
    github(repo+'/statuses/'+rev, dict(context=CONTEXT,state=value,
           description='VM101 isolated tests: '+value+'; cleanup confirmed'), token)


def run(c, folder, apply=False, fixture=None, token=None):
    validate(c)
    require(not apply or (fixture is None and (not c.get('report') or token)))
    path = folder/'ledger.json'
    ledger = api.read(path) if path.is_file() else {'seen':{},'pages':{},'cursor':0}
    seen = ledger['seen']
    now = int(time.time())
    jobs = {(s['repo'],s['ref']):s for _,s in api.states() if s['owner']==BOT
            and not s.get('private') and not s.get('snapshot')}
    def persist():
        if apply:
            api.save(path, ledger)
    errors = 0
    reports = 0
    for key, rec in list(seen.items()):
        repo,rev = key.split('/')
        if now-rec['seen']>30*86400:
            del seen[key]
            continue
        if not (apply and token and c.get('report') and rec.get('pending') and reports<3):
            continue
        if repo not in c['repos'] or rec['author'] not in c['repos'][repo]['authors']:
            continue
        job = jobs.get((repo,rev))
        if not job or job['id']!=rec['id'] or job['state'] not in api.DONE or job.get('clean') is not True:
            continue
        require(SHA.fullmatch(rev))
        if job.get('sha')!=rev:
            print('Unverified SHA, no status',repo,rev)
            rec['pending']=False
            continue
        value = {'passed':'success','failed':'failure'}.get(job['state'],'error')
        retry = rec.get('attempted',False)
        rec['attempted']=True
        persist()
        reports += 1
        try:
            publish(repo,rev,value,token,retry)
        except Exception as exc:
            print('Status pending',repo,rev,type(exc).__name__)
            errors += 1
            continue
        rec.update(pending=False,status=value)
        persist()
        print('Status',repo,rev,value)

    names = sorted(c['repos'])
    left = c.get('max_new',2)
    for _ in range(min(len(names),c.get('max_pages',3))):
        index = ledger['cursor']%len(names)
        repo = names[index]
        ledger['cursor'] = (index+1)%len(names)
        page = ledger['pages'].get(repo,1)
        p = c['repos'][repo]
        if api.private_access(repo,BOT):
            raise ValueError('private policy conflict')
        try:
            rows = (fixture.get(repo,[])[100*(page-1):100*page] if fixture is not None
                    else github(repo+f"/pulls?state=open&sort=updated&direction=desc&per_page=100&page={page}"))
            require(isinstance(rows,list) and len(rows)<=100)
        except Exception as exc:
            print('Page pending',repo,page,type(exc).__name__)
            errors += 1
            continue
        for row in rows:
            if not eligible(repo,p,row) or not recent(row,now,c.get('max_age_hours',0)):
                continue
            rev = row['head']['sha']
            key = repo+'/'+rev
            if key in seen:
                seen[key]['seen']=now
                continue
            old = jobs.get((repo,rev))
            if old:
                job_id = old['id']  # Recover after a crash between submit and ledger save.
            elif not left or len(seen)>=4096:
                break
            else:
                job_id = 'plan'
                if apply:
                    try:
                        job_id = api.submit(dict(p['job'],repo=repo,ref=rev),BOT)['id']
                    except ValueError as exc:
                        print('Deferred',repo,rev,'queue full' if str(exc)=='queue full' else 'invalid job')
                        if str(exc)!='queue full':
                            errors += 1
                        break
                print('Queue' if apply else 'Plan',repo,row['number'],rev,job_id)
                left -= 1
            seen[key] = dict(id=job_id,seen=now,pr=row['number'],author=row['user']['login'],
                             pending=c.get('report',False))
            persist()
        else:
            ledger['pages'][repo] = page+1 if len(rows)==100 else 1
        if not left:
            break
    persist()
    return int(bool(errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=POLICY)
    parser.add_argument('--fixture',type=Path,help='offline plan using a JSON object of repo -> PR array')
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    folder=api.ROOT/'pr-ci'
    if not args.apply:
        return run(api.read(args.config),folder,fixture=api.read(args.fixture) if args.fixture else None)
    require(args.fixture is None and args.config==POLICY)
    os.umask(0o077)
    metadata=POLICY.lstat()
    require(stat.S_ISREG(metadata.st_mode) and metadata.st_uid==0 and stat.S_IMODE(metadata.st_mode)==0o600)
    config=validate(api.read(POLICY))
    token=None
    if config.get('report'):
        credential = Path(os.environ['CREDENTIALS_DIRECTORY'])/'github-status'
        token=credential.read_text().strip()
        require(re.fullmatch('[a-zA-Z0-9_]{20,300}',token))
    folder.mkdir(mode=0o700,exist_ok=True)
    with (folder/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        return run(config,folder,apply=True,token=token)


if __name__=='__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print('VM101 PR poll failed:',type(error).__name__,file=sys.stderr)
        sys.exit(1)
