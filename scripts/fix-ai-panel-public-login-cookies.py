#!/usr/bin/env python3
"""Repair H03's AI-panel HTTPS proxy only. Preserve TLS and native authentication.
1Panel's browser must read its public RSA key and CSRF token. Force reissuance
of the RSA cookie on the public auth settings route, including stale cookies.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import tempfile

DOMAIN="ai-panel.asa-lab.ru"
SITE=14
UPSTREAM="http://100.107.107.119:19192"
PUBLISHER=Path("/opt/server-settings/panel-domain-publisher-061d8d6")
KEY=Path("/etc/server-settings/panel-domain-publisher.key")
BACKUP=Path("/var/lib/server-settings/ai-panel-login-cookie-fix-20261130")
COOKIE_REISSUE='''    set $asa_panel_request_cookie $http_cookie;
    if ($uri = /api/v2/core/auth/setting) {
        set $asa_panel_request_cookie "";
    }
    proxy_set_header Cookie $asa_panel_request_cookie;
'''
DEFAULT_FLAGS="    proxy_cookie_flags ~ secure httponly samesite=lax;"
BROWSER_FLAGS="    proxy_cookie_flags panel_public_key secure nohttponly samesite=lax;\n    proxy_cookie_flags pcsrftoken secure nohttponly samesite=lax;\n"

def need(ok,message):
    if not ok: raise RuntimeError(message)

def repair(content):
    need(content.count(DEFAULT_FLAGS)==1,"unexpected default cookie rule")
    need(content.count("    proxy_http_version 1.1;")==1,"unexpected proxy template")
    if "$asa_panel_request_cookie" not in content:
        content=content.replace("    proxy_http_version 1.1;\n","    proxy_http_version 1.1;\n"+COOKIE_REISSUE,1)
    else:
        need(COOKIE_REISSUE in content,"unexpected existing cookie override")
    if BROWSER_FLAGS not in content:
        need("proxy_cookie_flags panel_public_key" not in content and "proxy_cookie_flags pcsrftoken" not in content,"conflicting cookie rules")
        content=content.replace(DEFAULT_FLAGS,BROWSER_FLAGS+DEFAULT_FLAGS,1)
    return content

def api_client():
    need(os.geteuid()==0 and socket.gethostname()=="admins-MS-7D22","wrong host")
    for p in (PUBLISHER,PUBLISHER/"panelctl.py",PUBLISHER/"publish-panel-https.py",KEY):
        st=p.lstat()
        need(st.st_uid==0 and not p.is_symlink() and not st.st_mode&0o022,"untrusted API client")
    sys.path.insert(0,str(PUBLISHER))
    from panelctl import read_api_key
    s=importlib.util.spec_from_file_location("publisher",PUBLISHER/"publish-panel-https.py")
    m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
    return m.LoopbackPanelAPI(read_api_key(str(KEY)))

def check(a):
    rows=a.request("POST","/websites/search",{"page":1,"pageSize":100,"order":"null","orderBy":"created_at"})["items"]
    sites=[x for x in rows if x.get("primaryDomain")==DOMAIN]
    need(len(sites)==1 and sites[0]["id"]==SITE and sites[0]["alias"]==DOMAIN and sites[0]["type"]=="proxy","site identity mismatch")
    rows=a.request("POST","/websites/proxies",{"id":SITE})
    need(len(rows)==1 and rows[0]["name"]=="root" and rows[0]["match"]=="/" and rows[0]["proxyPass"]==UPSTREAM,"proxy identity mismatch")
    p=rows[0]["content"]
    need("deny all;" not in p and "asa-owner-panel-link-20261130" not in p,"unexpected access policy")
    return p

def apply(a,content):
    a.request("POST","/websites/proxies/file",{"websiteID":SITE,"name":"root","content":content})

def request(path,jar=None,method="GET",body=None):
    cmd=["curl","--noproxy","*","-sS","--max-time","8","--resolve",f"{DOMAIN}:443:127.0.0.1","-D","-","-o","/dev/null","-X",method,f"https://{DOMAIN}{path}"]
    if jar:cmd+=["-b",str(jar),"-c",str(jar)]
    if body is not None:cmd+=["-H","Content-Type: application/json","--data",body]
    p=subprocess.run(cmd,text=True,capture_output=True)
    need(p.returncode==0,"HTTPS request failed")
    return p.stdout

def key_flags(headers):
    rows=[line.lower().split(";",1)[1] for line in headers.splitlines() if line.lower().startswith("set-cookie: panel_public_key=") and ";" in line]
    need(len(rows)==1,"RSA public key cookie not reissued")
    flags=[x.strip() for x in rows[0].split(";")]
    need("secure" in flags and "httponly" not in flags and "samesite=lax" in flags,"RSA public key cookie still inaccessible to browser")
    need("cache-control: no-store" in headers.lower(),"no-store missing")

def verify():
    with tempfile.TemporaryDirectory(prefix="asa-panel-cookie-check-") as tmp:
        jar=Path(tmp)/"cookies"
        first=request("/api/v2/core/auth/setting",jar)
        key_flags(first)
        need(jar.exists(),"test cookie jar missing")
        # Simulate the legacy HttpOnly cookie; the next request must replace it.
        old=jar.read_text()
        lines=old.splitlines()
        indexes=[i for i,line in enumerate(lines) if "\tpanel_public_key\t" in line]
        need(len(indexes)==1,"test cookie jar missing public RSA key")
        i=indexes[0]
        if not lines[i].startswith("#HttpOnly_"):lines[i]="#HttpOnly_"+lines[i]
        jar.write_text("\n".join(lines)+"\n")
        second=request("/api/v2/core/auth/setting",jar)
        key_flags(second)
        need(any("\tpanel_public_key\t" in l and not l.startswith("#HttpOnly_") for l in jar.read_text().splitlines()),"stale HttpOnly cookie not replaced")
    h=request("/")
    need(any(l.startswith("HTTP/") and " 404" in l for l in h.splitlines()),"native entrance protection changed")
    # 1Panel may return HTTP 200 with an application-level 401/403 and no data.
    p=subprocess.run(["curl","--noproxy","*","-sS","--max-time","8","--resolve",f"{DOMAIN}:443:127.0.0.1","-X","POST","-H","Content-Type: application/json","--data","{}","-w","\\n%{http_code}",f"https://{DOMAIN}/api/v2/core/settings/search"],capture_output=True,text=True,check=True)
    body,code=p.stdout.rsplit(chr(10),1)
    if code not in ("401","403"):
        j=json.loads(body)
        need(code=="200" and j.get("code") in (401,403) and j.get("data") is None,"anonymous admin API response unexpected")
    print("RSA_COOKIE_READABLE_PASS STALE_HTTPONLY_REPLACED_PASS ROOT_404 ANONYMOUS_ADMIN_DENIED",flush=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    a=api_client();before=check(a);after=repair(before)
    if not args.apply:
        print("PLAN_OK", "change_required" if before!=after else "already_configured");return
    if before!=after:
        os.umask(0o077)
        BACKUP.mkdir(mode=0o700,parents=False,exist_ok=True)
        need(not BACKUP.is_symlink(),"unsafe backup dir")
        old=BACKUP/"prior-proxy.conf"
        if old.exists():need(old.read_text()==before,"prior snapshot differs")
        else:old.write_text(before)
        apply(a,after)
    try:
        for attempt in range(8):
            time.sleep(2)
            try:
                need(check(a)==after,"proxy readback mismatch")
                verify()
                break
            except (RuntimeError,ValueError,subprocess.SubprocessError):
                if attempt==7:raise
        print("AI_PANEL_HTTPS_LOGIN_COOKIE_FIX_PASS")
    except BaseException:
        if before!=after:apply(a,before)
        raise
if __name__=="__main__":
    try:main()
    except Exception as e:
        print("FAILED",type(e).__name__,str(e) if isinstance(e,RuntimeError) else "",file=sys.stderr)
        sys.exit(1)
