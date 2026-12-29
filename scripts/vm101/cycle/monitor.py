"""One-minute checks, structured system journal alerts, no job output."""
import time,os,json,shutil,sys,syslog
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import api

def issues(now,jobs,health,free):
    alerts=[]
    if now-health.get('heartbeat',0)>90:alerts.append('worker offline')
    if free<12*1024**3:alerts.append('disk reserve low')
    for d,s in jobs:
        detail=None
        if s['state']=='queued' and now-s['queued']>1800:detail='queue age'
        if s['state']=='running' and now-s.get('phase_start',now)>(3000 if s.get('phase')=='vitest' else 1850 if s.get('phase')=='preview' else 900):detail='long phase'
        if s['state']=='failed' and now-s.get('finished',0)<3600:detail='check failed'
        if s['state'] in api.DONE and not s.get('clean'):detail='cleanup incomplete'
        if detail:alerts.append(d.name+' '+detail)
    return sorted(alerts)

if __name__=='__main__':
    os.umask(0o077)
    f=api.ROOT/'alerts.json'
    new=issues(time.time(),api.states(),api.read(api.ROOT/'health.json'),shutil.disk_usage(api.ROOT).free)
    old=api.read(f) if f.exists() else []
    for alert in set(new)-set(old):
        syslog.syslog(syslog.LOG_WARNING,'VM101 '+alert)
    for alert in set(old)-set(new):
        syslog.syslog(syslog.LOG_INFO,'VM101 resolved '+alert)
    api.save(f,new)
