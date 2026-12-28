import os,sys,json,time,subprocess as sp,threading,hashlib,secrets,shutil,signal,re,base64,urllib.parse,requests
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from api import ROOT,JOBS,DONE,read,save,states
HERE=Path(__file__).resolve().parent
os.umask(0o077)
IMAGES=read(ROOT/'images.json')
class Failed(Exception):pass
class Cancelled(Exception):pass

def docker(*args):
    return sp.check_output(['docker',*args],stderr=sp.DEVNULL,text=True,timeout=25).strip()
def project(job):return 'cycle'+job.name
def owned(job):
    return docker('ps','-aq','--no-trunc','--filter','label=ru.asa.cycle='+job.name,'--filter','label=com.docker.compose.project='+project(job)).split()
def cleanup(job):
    for cid in owned(job):
        docker('rm','-fv',cid)
    if (job/'git').exists():shutil.rmtree(job/'git')
    for name in ['src.tgz','dep.tgz','compose.json','config.json']:
        (job/name).unlink(missing_ok=True)
    return not owned(job)
def manifest(job,cfg,state):
    tag=job.name
    def service(image,user,ram,cpu,tmp):
        return dict(image=IMAGES[image],pull_policy='never',user=user,read_only=True,network_mode='service:app',cap_drop=['ALL'],security_opt=['no-new-privileges:true'],pids_limit=192,mem_limit=ram,memswap_limit=ram,cpus=cpu,tmpfs=tmp,logging=dict(driver='none'),labels={'ru.asa.cycle':tag},restart='no',stop_grace_period='2s')
    pw=secrets.token_hex(18)
    app=service('app','65534:65534','4g',2.5,['/tmp:rw,nosuid,nodev,size=2300m,mode=1777,nr_inodes=150000'])
    app.update(network_mode='none',entrypoint=['/bin/sleep'],command=['3400'],init=True,shm_size='256m',working_dir='/tmp',environment=dict(PORT=str(cfg['port']),HOME='/tmp',DATABASE_URL='postgresql://test:'+pw+'@127.0.0.1:5432/test',REDIS_URL='redis://127.0.0.1:6379',S3_ENDPOINT='http://127.0.0.1:9000',AWS_ACCESS_KEY_ID='testonly',AWS_SECRET_ACCESS_KEY=pw))
    result={'app':app}
    if 'postgres' in cfg['services']:
        db=service('postgres','999:999','768m',0.6,['/var/lib/postgresql/data:rw,uid=999,gid=999,mode=0700,size=400m','/var/run/postgresql:rw,uid=999,gid=999,mode=0755,size=4m','/tmp:size=16m'])
        db.update(environment=dict(POSTGRES_USER='test',POSTGRES_PASSWORD=pw,POSTGRES_DB='test'),command=['postgres','-c','listen_addresses=127.0.0.1','-c','shared_buffers=32MB'])
        result['postgres']=db
    if 'redis' in cfg['services']:
        r=service('redis','999:999','256m',0.35,['/data:rw,uid=999,gid=999,size=64m','/tmp:size=8m'])
        r.update(entrypoint=['redis-server'],command=['--bind','127.0.0.1','--save','','--maxmemory','128mb'])
        result['redis']=r
    if 'minio' in cfg['services']:
        m=service('minio','1000:1000','1024m',0.65,['/data:rw,uid=1000,gid=1000,size=512m','/tmp:size=64m'])
        m.update(environment=dict(MINIO_ROOT_USER='testonly',MINIO_ROOT_PASSWORD=pw,HOME='/tmp'),entrypoint=['/usr/local/bin/minio'],command=['server','/data','--address','127.0.0.1:9000','--console-address','127.0.0.1:9001'])
        result['minio']=m
    save(job/'compose.json',dict(services=result))
    return pw

def cycle(job,state):
    state.update(state='running',phase='init')
    save(job/'state.json',state)
    if (job/'cancel').exists() or not (job/'config.json').is_file():
        state.update(state='cancelled' if (job/'cancel').exists() else 'interrupted',finished=int(time.time()),clean=cleanup(job))
        save(job/'report.json',state);save(job/'state.json',state)
        return
    cfg=read(job/'config.json')
    cfg.setdefault('after','')
    deadline=time.monotonic()+cfg['timeout']
    log=job/'log.txt'
    preview=None
    def tick():
        if (job/'cancel').exists():raise Cancelled()
        if time.monotonic()>deadline:raise Failed('deadline')
    def phase(name):
        tick()
        save(ROOT/'health.json',dict(heartbeat=int(time.time()),phase=name))
        state.update(phase=name,state='running')
        state.setdefault('timeline',{})[name]=int(time.time())
        save(job/'state.json',state)
    def command(cmd,data=None,limit=40000,binary=False,seconds=300):
        tick()
        stop=time.monotonic()+seconds
        p=sp.Popen(cmd,stdin=sp.PIPE if data is not None else sp.DEVNULL,stdout=sp.PIPE,stderr=sp.DEVNULL if binary else sp.STDOUT,start_new_session=True)
        buf=bytearray()
        def drain():
            while chunk:=p.stdout.read(16384):
                buf.extend(chunk)
                if len(buf)>limit:del buf[:-limit]
        def feed():
            try:
                with p.stdin:
                    if isinstance(data,Path):
                        with data.open('rb') as f:shutil.copyfileobj(f,p.stdin)
                    else:p.stdin.write(data)
            except BrokenPipeError:pass
        reader=threading.Thread(target=drain,daemon=True);reader.start()
        if data is not None: threading.Thread(target=feed,daemon=True).start()
        try:
            while p.poll() is None:
                tick()
                if time.monotonic()>stop:raise Failed('step timeout')
                time.sleep(.15)
        finally:
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGKILL);p.wait()
        reader.join(2)
        if not binary:
            with log.open('a') as f:
                f.write('\n'+state['phase']+' exit='+str(p.returncode)+'\n'+bytes(buf).decode(errors='replace').replace(password,'[hidden]')+'\n')
        if p.returncode:raise Failed('exit '+str(p.returncode))
        return bytes(buf)
    def download(url,path,limit):
        total=0;digest=hashlib.sha512()
        with requests.get(url,timeout=(6,20),stream=True,allow_redirects=False) as resp:
            if resp.status_code!=200:raise Failed('source HTTP '+str(resp.status_code))
            with path.open('wb') as f:
                for chunk in resp.iter_content(131072):
                    tick();total+=len(chunk)
                    if total>limit:raise Failed('download limit')
                    digest.update(chunk);f.write(chunk)
        return total,base64.b64encode(digest.digest()).decode()
    password=secrets.token_hex(32)
    try:
        state.update(started=int(time.time()),services=cfg['services'])
        phase('source')
        if shutil.disk_usage(ROOT).free<10*1024**3:raise Failed('disk reserve')
        repo=cfg['repo'];ref=cfg['ref']
        from details import allowed
        if state.get('snapshot'):
            if state.get('private') and repo not in allowed(ROOT,state['owner']):raise Failed('private access revoked')
            src=job/'src.tgz'
            digest=hashlib.sha256(src.read_bytes()).hexdigest()
            if digest!=cfg['snapshot_sha256']:raise Failed('snapshot mismatch')
            state.update(source='client-snapshot',client_sha=ref,archive_sha256=digest,archive_bytes=src.stat().st_size)
        elif state.get('private'):
            if repo not in allowed(ROOT,state['owner']):raise Failed('private access revoked')
            keys=Path('/etc/asa-cycle-git')
            import stat
            for path in [keys,keys/repo,keys/'known_hosts']:
                info=path.lstat()
                if info.st_uid!=0 or (path==keys and (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode)!=0o700)) or (path!=keys and (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode)!=0o600)):
                    raise Failed('invalid private source permissions')
            gitdir=job/'git'
            src=job/'src.tgz'
            ssh=f'/usr/bin/ssh -F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile={keys}/known_hosts -o HostKeyAlgorithms=ssh-ed25519 -o ConnectTimeout=8 -i {keys}/{repo}'
            git=['prlimit','--fsize=536870912','--','git','-c','core.sshCommand='+ssh,'-c','protocol.allow=never','-c','protocol.ssh.allow=always','-c','fetch.fsckObjects=true','--git-dir='+str(gitdir)]
            command(git+['init','--bare','-q'],binary=True)
            if re.fullmatch('pr/[0-9]+',ref):ref='refs/pull/'+ref[3:]+'/head'
            elif not re.fullmatch('[a-f0-9]{40}',ref):ref='refs/heads/'+ref
            command(git+['fetch','--no-tags','--no-recurse-submodules','--depth=1','ssh://git@ssh.github.com:443/spikeal8-maker/'+repo+'.git',ref],binary=True,seconds=150)
            sha=command(git+['rev-parse','--verify','FETCH_HEAD^{commit}'],binary=True).decode().strip()
            if not re.fullmatch('[a-f0-9]{40}',sha) or (len(ref)==40 and '/' not in ref and ref!=sha):raise Failed('private ref mismatch')
            command(git+['archive','--format=tar.gz','--prefix=repo/','--output='+str(src),sha],binary=True,seconds=90)
            shutil.rmtree(gitdir)
            if src.stat().st_size>350*1024**2:raise Failed('archive limit')
            state.update(sha=sha,archive_bytes=src.stat().st_size,source='private-ssh')
        else:
            api='https://api.github.com/repos/spikeal8-maker/'+repo
            if re.fullmatch('pr/[0-9]+',ref):ref='pull/'+ref[3:]+'/head'
            if not re.fullmatch('[a-f0-9]{40}',ref):
                r=requests.get(api+'/commits/'+urllib.parse.quote(ref,safe=''),timeout=15,allow_redirects=False)
                if r.status_code!=200:raise Failed('ref HTTP '+str(r.status_code))
                ref=r.json()['sha']
            if not re.fullmatch('[a-f0-9]{40}',ref):raise Failed('invalid SHA')
            state['sha']=ref
            src=job/'src.tgz'
            state['archive_bytes']=download('https://codeload.github.com/spikeal8-maker/'+repo+'/tar.gz/'+ref,src,350*1024**2)[0]
        phase('compose')
        password=manifest(job,cfg,state)
        command(['docker','compose','--project-name',project(job),'--file',str(job/'compose.json'),'up','-d','--no-build','--pull','never'],seconds=90)
        def cid(name):
            found=[x for x in owned(job) if docker('inspect','-f','{{index .Config.Labels "com.docker.compose.service"}}',x)==name]
            if len(found)!=1:raise Failed('missing service '+name)
            return found[0]
        app=cid('app')
        prefix=['docker','exec','-i',app]
        def shell(code,**kw):return command(prefix+['sh','-es'],code.encode(),**kw)
        phase('services')
        for svc in cfg['services']:
            target=cid(svc)
            for i in range(35):
                tick()
                if svc=='postgres':probe=['docker','exec',target,'psql','-U','test','-d','test','-Atc','SELECT 42']
                elif svc=='redis':probe=['docker','exec',target,'redis-cli','ping']
                else:probe=['docker','exec',app,'curl','-fsS','--max-time','2','http://127.0.0.1:9000/minio/health/ready']
                if sp.run(probe,capture_output=True,timeout=5).returncode==0:break
                time.sleep(.5)
            else:raise Failed('health '+svc)
            state.setdefault('ready',[]).append(svc)
        phase('extract')
        command(prefix+['sh','-ec','mkdir /tmp/src; tar xzf - -C /tmp/src --strip-components=1 --no-same-owner --no-same-permissions'],src)
        src.unlink()
        if cfg['npm_ci']:
            phase('dependencies')
            lock=json.loads(shell('cat /tmp/src/package-lock.json',limit=3000000,binary=True))
            total=0
            for name,dep in lock['packages'].items():
                if not name or dep.get('link'):continue
                url=dep.get('resolved','')
                if not re.fullmatch(r'https://registry\.npmjs\.org/[A-Za-z0-9@_./%+~-]+\.tgz',url) or '..' in url:raise Failed('registry denied')
                size,digest=download(url,job/'dep.tgz',32000000);total+=size
                if total>300000000 or dep.get('integrity')!='sha512-'+digest:raise Failed('lock integrity/size')
                command(prefix+['node','-e',"""const c=require('/usr/lib/node_modules/npm/node_modules/cacache');process.stdin.pipe(c.put.stream('/tmp/npm/_cacache','pkg-'+process.argv[1]))""",digest],job/'dep.tgz')
            shell('cd src; npm ci --offline --cache /tmp/npm --ignore-scripts --no-audit --no-fund')
        phase('build')
        football=cfg['profile']=='football'
        node=cfg['profile']=='node'
        build=cfg['build'] or ('node bundle.cjs' if football else 'npm run build --if-present' if node else 'true')
        shell('cd src\n'+build)
        phase('test')
        test=cfg['test'] or ('node --test test.cjs' if football else 'npm test --if-present' if node else 'python3 -m unittest discover' if cfg['profile']=='python' else 'true')
        shell('cd src\n'+test,seconds=520)
        phase('start')
        start=cfg['start'] or ('node worker/preview.mjs' if football else 'npm start' if node else 'python3 -m http.server "$PORT" --bind 127.0.0.1')
        command(['docker','exec','-d','-w','/tmp/src',app,'sh','-ec','exec >/tmp/app.log 2>&1\n'+start])
        port=cfg['port']
        shell('for i in $(seq 1 50); do if curl --max-time 2 -fsS -o /dev/null http://127.0.0.1:$PORT/; then exit 0; fi; sleep .4; done; tail -c 2048 /tmp/app.log; exit 1',seconds=40)
        phase('http')
        perf=shell('for i in 1 2 3;do curl -fsS -o /dev/null -w "%{time_total}\\n" http://127.0.0.1:$PORT/;done')
        state['http_ms']=[round(float(t)*1000,1) for t in perf.splitlines()]
        phase('browser')
        options=json.dumps({k:cfg[k] for k in ('port','profile','selector','expect','click','after')})
        out=command(prefix+['node','-',options],HERE/'browser.js',seconds=110)
        state['screens']=[]
        for name in ['desktop.jpg','mobile.jpg']:
            raw=command(prefix+['cat','/tmp/'+name],limit=650000,binary=True,seconds=8)
            if not raw.startswith(b'\xff\xd8') or not raw.endswith(b'\xff\xd9'):raise Failed('invalid JPEG')
            (job/name).write_bytes(raw);state['screens'].append(name)
        if cfg['preview']:
            deadline=time.monotonic()+cfg['preview']+5
            bridge='EXEC:/usr/bin/docker exec -i '+app+' python3 /tmp/bridge.py '+str(port)
            command(prefix+['sh','-c','cat > /tmp/bridge.py'],HERE/'bridge.py')
            for local in range(49101,49121):
                preview=sp.Popen(['socat','TCP4-LISTEN:'+str(local)+',bind=127.0.0.1,reuseaddr,fork,max-children=12',bridge],stdout=sp.DEVNULL,stderr=sp.DEVNULL,start_new_session=True)
                time.sleep(.15)
                if preview.poll() is None:break
            else:raise Failed('preview unavailable')
            state['preview_port']=local
            state['expires']=int(time.time()+cfg['preview'])
            phase('preview')
            while time.time()<state['expires']:tick();time.sleep(.4)
        state['state']='passed'
    except Cancelled:state['state']='cancelled'
    except Exception as e:
        state.update(state='failed',reason=str(e)[:120] if isinstance(e,Failed) else type(e).__name__)
    finally:
        if preview and preview.poll() is None:
            os.killpg(preview.pid,signal.SIGTERM);preview.wait()
        state.pop('preview_port',None)
        state['clean']=False
        try:state['clean']=cleanup(job)
        finally:
            state['finished']=int(time.time())
            save(job/'report.json',state);save(job/'state.json',state)

def service():
    while True:
        work=[]
        for job,state in states():
            if state['state']=='staging' and time.time()-state['queued']>90:
                state['state']='interrupted'
            if state['state']=='running' or (state['state'] in DONE and not state.get('clean')):
                if state['state']=='running':state['state']='interrupted'
                state.update(clean=cleanup(job),finished=int(time.time()))
                save(job/'report.json',state);save(job/'state.json',state)
            if state['state']=='queued':work.append((state['queued'],job,state))
            if state.get('clean'):
                age=time.time()-state['finished']
                if age>7*86400:(job/'log.txt').unlink(missing_ok=True)
                if age>14*86400:shutil.rmtree(job)
        save(ROOT/'health.json',dict(heartbeat=int(time.time()),queued=len(work)))
        if work:
            _,job,state=min(work)
            cycle(job,state)
        else:time.sleep(2)

if __name__=='__main__':service()
