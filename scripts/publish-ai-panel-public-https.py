#!/usr/bin/env python3
"""H03 public HTTPS for H04's native 1Panel entrance. No credentials in output.
The temporary owner-link delivery is restricted to two known Tailnet peers;
finalize removes it. Native 1Panel login remains mandatory.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

HOST="admins-MS-7D22"
DOMAIN="ai-panel.asa-lab.ru"
SITE=14
UPSTREAM="http://100.107.107.119:19192"
STATE=Path("/var/lib/server-settings/ai-panel-public-20261130")
PUBLISHER=Path("/opt/server-settings/panel-domain-publisher-061d8d6")
BOOTSTRAP="/asa-owner-panel-link-20261130"
SSH=["ssh","-i","/root/.ssh/asa-ai-server_ed25519","-o","IdentitiesOnly=yes","-o","BatchMode=yes","-o","ConnectTimeout=8","-o","StrictHostKeyChecking=yes","-o","HostKeyAlias=192.168.1.11","asa@100.107.107.119",'test "$(hostname)" = asa-ai-server && sudo -n python3 -']
REMOTE=r'''
import importlib.util,json,os,pathlib,re,secrets,socket,sqlite3,sys,urllib.request,urllib.error
assert socket.gethostname()=="asa-ai-server" and os.geteuid()==0
state=pathlib.Path("/var/lib/asa-ai-host-baseline/panel-public-entry-20261130.json")
def values():
    with sqlite3.connect("file:/opt/1panel/db/core.db?mode=ro",uri=True) as db:
        return dict(db.execute("select key,value from settings where key in ('SecurityEntrance','NoAuthSetting','MFAStatus','ComplexityVerification')"))
def status(path):
    try:
        with urllib.request.urlopen("http://127.0.0.1:19192"+path,timeout=6) as r:
            return r.status
    except urllib.error.HTTPError as e: return e.code
spec=importlib.util.spec_from_file_location("panel","/srv/asa-ai/config/ai-server-1panel-compose.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);p=m.Panel()
def update(k,v):p.post("/core/settings/update",{"key":k,"value":v})
def restore(saved):
    update("SecurityEntrance",saved["previous_entrance"])
    update("NoAuthSetting",saved["previous_noauth"])
    v=values()
    assert v["SecurityEntrance"]==saved["previous_entrance"] and v["NoAuthSetting"]==saved["previous_noauth"]
v=values()
assert v["ComplexityVerification"]=="Enable"
if MODE=="prepare":
    assert not state.is_symlink() and len(v["SecurityEntrance"])>=5
    if state.exists():
        saved=json.loads(state.read_text())
        assert v["SecurityEntrance"]==saved["previous_entrance"] and v["NoAuthSetting"]==saved["previous_noauth"]
        new=saved["entrance"]
    else:
        new=secrets.token_hex(24)
        saved={"previous_entrance":v["SecurityEntrance"],"previous_noauth":v["NoAuthSetting"],"entrance":new}
        os.umask(0o077)
        with state.open("x") as f:json.dump(saved,f)
    try:
        update("NoAuthSetting","404")
        update("SecurityEntrance",new)
        actual=values()
        assert actual["SecurityEntrance"]==new and actual["NoAuthSetting"]=="404"
        assert status("/"+new)==200 and status("/")==404 and status("/"+saved["previous_entrance"])==404
    except BaseException:
        restore(saved)
        raise
    print(new)
elif MODE=="current":
    saved=json.loads(state.read_text())
    assert v["SecurityEntrance"]==saved["entrance"] and v["NoAuthSetting"]=="404"
    print(saved["entrance"])
elif MODE=="rollback":
    saved=json.loads(state.read_text());restore(saved);print("ROLLED_BACK")
'''
def require(ok,msg):
    if not ok: raise RuntimeError(msg)

def remote(mode):
    p=subprocess.run(SSH,input="MODE="+repr(mode)+"\n"+REMOTE,text=True,capture_output=True,timeout=60)
    require(p.returncode==0,"H04 native entrance operation failed: "+mode)
    out=p.stdout.strip()
    if mode!="rollback":require(re.fullmatch(r"[a-f0-9]{48}",out),"unexpected entrance operation result")
    return out

def api_client():
    require(os.geteuid()==0 and socket.gethostname()==HOST,"wrong H03")
    for p in (PUBLISHER,PUBLISHER/"panelctl.py",PUBLISHER/"publish-panel-https.py",Path("/etc/server-settings/panel-domain-publisher.key")):
        st=p.lstat()
        require(st.st_uid==0 and not p.is_symlink() and not st.st_mode&0o022,"untrusted API client")
    sys.path.insert(0,str(PUBLISHER))
    from panelctl import read_api_key
    s=importlib.util.spec_from_file_location("publisher",PUBLISHER/"publish-panel-https.py")
    m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
    return m.LoopbackPanelAPI(read_api_key("/etc/server-settings/panel-domain-publisher.key")),m

def proxy(m,entry=None):
    s=m.proxy_content(True)
    require(s.startswith("location / {") and s.count("proxy_pass http://127.0.0.1:19192;")==1,"base template changed")
    s=s.replace("location / {","location ^~ / {",1).replace("proxy_pass http://127.0.0.1:19192;",f"proxy_pass {UPSTREAM};",1)
    # Installed H03 publisher can be older than the GitHub version. Normalize
    # these two browser-readable cookies before publication, not all cookies.
    cookie_override = '    set $asa_panel_request_cookie $http_cookie;\n    if ($uri = /api/v2/core/auth/setting) {\n        set $asa_panel_request_cookie "";\n    }\n    proxy_set_header Cookie $asa_panel_request_cookie;\n'
    key_flags = "    proxy_cookie_flags panel_public_key secure nohttponly samesite=lax;\n"
    csrf_flags = "    proxy_cookie_flags pcsrftoken secure nohttponly samesite=lax;\n"
    fallback = "    proxy_cookie_flags ~ secure httponly samesite=lax;"
    require(s.count(fallback)==1,"unexpected cookie rule")
    if "$asa_panel_request_cookie" not in s:
        s=s.replace("    proxy_http_version 1.1;\n","    proxy_http_version 1.1;\n"+cookie_override,1)
    else:
        require(cookie_override in s,"unexpected cookie override")
    for flag in (key_flags,csrf_flags):
        if flag not in s:s=s.replace(fallback,flag+fallback,1)
    require(s.index(key_flags)<s.index(fallback) and s.index(csrf_flags)<s.index(fallback),"wrong cookie rule order")
    if entry:
        require(re.fullmatch(r"[a-f0-9]{48}",entry),"invalid entrance")
        private='    set $asa_owner_link "$remote_addr:$uri";\n'
        private+='    if ($asa_owner_link ~ "^(127[.]0[.]0[.]1|100[.]96[.]255[.]113|100[.]98[.]113[.]107):'+BOOTSTRAP+'$") { return 302 https://'+DOMAIN+'/'+entry+'; }\n'
        private+='    if ($uri = '+BOOTSTRAP+') { return 404; }\n'
        s=s.replace("location ^~ / {\n","location ^~ / {\n"+private,1)
    return s

def check(a):
    rows=a.request("POST","/websites/search",{"page":1,"pageSize":100,"order":"null","orderBy":"created_at"})["items"]
    sites=[x for x in rows if x.get("primaryDomain")==DOMAIN]
    require(len(sites)==1 and sites[0]["id"]==SITE and sites[0]["alias"]==DOMAIN and sites[0]["type"]=="proxy","site identity mismatch")
    rows=a.request("POST","/websites/proxies",{"id":SITE})
    require(len(rows)==1 and rows[0]["name"]=="root" and rows[0]["match"]=="/" and rows[0]["proxyPass"]==UPSTREAM,"proxy identity mismatch")
    cert=a.request("GET","/websites/ssl/13")
    require(cert["primaryDomain"]==DOMAIN and cert["status"]=="ready" and cert["autoRenew"] is True,"certificate not ready")
    https=a.request("GET",f"/websites/{SITE}/https")
    require(https["enable"] is True and https["httpConfig"]=="HTTPToHTTPS","HTTPS not ready")
    require(set(socket.gethostbyname_ex(DOMAIN)[2])=={"94.29.44.211"},"DNS mismatch")
    return rows[0]["content"]

def apply(a,s):
    a.request("POST","/websites/proxies/file",{"websiteID":SITE,"name":"root","content":s})
def request(path,tls=True,method="GET",body=None):
    scheme,port=("https",443) if tls else ("http",80)
    args=["curl","--noproxy","*","-sS","--max-time","8","--resolve",f"{DOMAIN}:{port}:127.0.0.1","-X",method,"-w","\n%{http_code}",f"{scheme}://{DOMAIN}{path}"]
    if body is not None:args+=["-H","Content-Type: application/json","--data",body]
    p=subprocess.run(args,text=True,capture_output=True)
    require(p.returncode==0,"HTTPS check failed")
    data,status=p.stdout.rsplit("\n",1)
    return int(status),data
def verify_once(entry,staged):
    for _ in range(12):
        try:
            code,html=request("/"+entry)
            if code==200 and "/assets/" in html:break
        except Exception:pass
        time.sleep(1)
    else: raise RuntimeError("native login page not confirmed")
    require(request("/")[0]==404,"unauthorized root not rejected")
    require(request("/asaadmin")[0]==404,"old entrance still available")
    require(request("/",False)[0] in (301,308),"HTTP redirect failed")
    code,body=request("/api/v2/core/settings/search",method="POST",body="{}")
    try:j=json.loads(body)
    except ValueError:j={}
    require(code in (401,403) or j.get("code") in (401,403),"anonymous settings API not denied")
    expected=302 if staged else 404
    for _ in range(12):
        status,_=request(BOOTSTRAP)
        if status==expected:break
        time.sleep(1)
    else: raise RuntimeError("delivery route unexpected status="+str(status))
    print("TLS_LOGIN_PAGE_PASS ROOT_404 OLD_ENTRY_404 ANONYMOUS_API_DENIED HTTP_REDIRECT_PASS",flush=True)

def verify(entry,staged):
    for attempt in range(3):
        try:
            time.sleep(3)
            verify_once(entry,staged)
            return
        except RuntimeError as exc:
            if attempt==2:raise
            print("RETRY_VERIFY_AFTER_RELOAD",attempt+1,flush=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=["plan","prepare","finalize","rollback"])
    args=parser.parse_args()
    a,m=api_client()
    current=check(a)
    if args.stage=="plan":
        require("allow 100.96.255.113;" in current and "deny all;" in current,"not staged private proxy")
        print("PLAN_OK public HTTPS native entrance, temporary private delivery, then finalize");return
    if args.stage=="prepare":
        require("allow 100.96.255.113;" in current and "deny all;" in current,"not staged private proxy")
        os.umask(0o077)
        require(not STATE.is_symlink(),"unsafe rollback directory")
        STATE.mkdir(mode=0o700,parents=False,exist_ok=True)
        prior=STATE/"prior-proxy.conf"
        if prior.exists():require(prior.read_text()==current,"existing rollback snapshot differs")
        else:prior.write_text(current)
        entry=remote("prepare")
        try:
            print("H04_NATIVE_ENTRANCE_PASS",flush=True)
            apply(a,proxy(m,entry))
            print("H03_PROXY_UPDATE_PASS",flush=True)
            verify(entry,True)
        except BaseException:
            apply(a,current)
            remote("rollback")
            raise
        print("PUBLIC_HTTPS_STAGED_OWNER_DELIVERY_READY",flush=True)
    elif args.stage=="finalize":
        require(STATE.is_dir() and BOOTSTRAP in current,"not staged owner delivery")
        entry=remote("current")
        apply(a,proxy(m))
        try:verify(entry,False)
        except BaseException:
            apply(a,current)
            raise
        print("PUBLIC_HTTPS_FINALIZED_NO_TAILNET_CLIENT_ALLOWLIST",flush=True)
    else:
        require(STATE.is_dir(),"rollback state absent")
        apply(a,(STATE/"prior-proxy.conf").read_text())
        remote("rollback")
        print("PRIVATE_PROXY_AND_OLD_NATIVE_ENTRANCE_RESTORED",flush=True)
if __name__=="__main__":
    try:main()
    except Exception as e:
        safe=str(e) if isinstance(e,RuntimeError) else type(e).__name__
        safe=re.sub(r"[a-f0-9]{32,}","[redacted]",safe)
        print("FAILED",safe,file=sys.stderr)
        sys.exit(1)
