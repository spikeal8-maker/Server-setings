#!/usr/bin/env python3
"""Publish H04 1Panel through a dedicated H03 HTTPS vhost, private peer allowlist.
Do not enable public panel login while H04 MFA is disabled. No changes to H04
panel credentials, firewall, existing MCP/FRP, other sites or Tailscale policy.
"""
import argparse
import datetime as dt
import importlib.util
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

HOST="admins-MS-7D22"
DOMAIN="ai-panel.asa-lab.ru"
SITE=14
CERT=13
IP="94.29.44.211"
UPSTREAM="http://100.107.107.119:19192"
SINK="http://127.0.0.1:1"
PUBLISHER=Path("/opt/server-settings/panel-domain-publisher-061d8d6")
KEY="/etc/server-settings/panel-domain-publisher.key"
# H03 local verification + two individually verified owner devices.
ALLOW=("127.0.0.1","100.75.149.26","100.96.255.113","100.98.113.107")

def require(ok,msg):
    if not ok: raise RuntimeError(msg)

def load_client():
    require(os.geteuid()==0 and socket.gethostname()==HOST,"wrong host")
    for p in (PUBLISHER,PUBLISHER/"panelctl.py",PUBLISHER/"publish-panel-https.py",Path(KEY)):
        st=p.lstat()
        require(st.st_uid==0 and not p.is_symlink() and not st.st_mode&0o022,"untrusted API client")
    sys.path.insert(0,str(PUBLISHER))
    from panelctl import read_api_key
    spec=importlib.util.spec_from_file_location("publisher",PUBLISHER/"publish-panel-https.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    return m.LoopbackPanelAPI(read_api_key(KEY)),m

def status(path,tls=True):
    scheme,port=("https",443) if tls else ("http",80)
    return int(subprocess.check_output(["curl","--noproxy","*","-sS","--max-time","8",
        "--resolve",f"{DOMAIN}:{port}:127.0.0.1","-o","/dev/null","-w","%{http_code}",
        f"{scheme}://{DOMAIN}{path}"],text=True))

def eventually(check,label):
    for _ in range(12):
        try:
            if check(): return
        except (OSError,ValueError,subprocess.SubprocessError):
            pass
        time.sleep(1)
    raise RuntimeError(label)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    a,m=load_client()
    sites=a.request("POST","/websites/search",{"page":1,"pageSize":100,"order":"null","orderBy":"created_at"})["items"]
    rows=[s for s in sites if s.get("primaryDomain")==DOMAIN]
    require(len(rows)==1 and rows[0].get("id")==SITE and rows[0].get("alias")==DOMAIN and rows[0].get("type")=="proxy","wrong site")
    proxies=a.request("POST","/websites/proxies",{"id":SITE})
    require(len(proxies)==1 and proxies[0].get("name")=="root" and proxies[0].get("match")=="/" and proxies[0].get("proxyPass")==SINK,"wrong staging proxy")
    cert=a.request("GET",f"/websites/ssl/{CERT}")
    require(cert.get("id")==CERT and cert.get("primaryDomain")==DOMAIN and cert.get("provider")=="http" and cert.get("status")=="ready","wrong cert")
    require(not any(cert.get(k) for k in ("pushDir","execShell","pushNode","domains","otherDomains")),"unexpected cert side effects")
    require(dt.datetime.fromisoformat(cert["expireDate"].replace("Z","+00:00"))>dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=1),"expiry")
    require(set(socket.gethostbyname_ex(DOMAIN)[2])=={IP},"wrong DNS")
    require(subprocess.check_output(["curl","--noproxy","*","-sS","--max-time","5","-o","/dev/null","-w","%{http_code}",UPSTREAM+"/asaadmin"],text=True)=="200","upstream unreachable")
    proxy=m.proxy_content(True)
    require(proxy.count("proxy_pass http://127.0.0.1:19192;")==1 and proxy.startswith("location / {"),"unexpected base template")
    # Keep the existing tested 1Panel browser-cookie/WebSocket compatibility.
    proxy=proxy.replace("location / {","location ^~ / {\n    satisfy all;\n"+"\n".join(f"    allow {ip};" for ip in ALLOW)+"\n    deny all;",1)
    proxy=proxy.replace("proxy_pass http://127.0.0.1:19192;",f"proxy_pass {UPSTREAM};",1)
    if not args.apply:
        print("PLAN_OK private peers",",".join(ALLOW));return
    if not cert.get("autoRenew"):
        payload={k:cert.get(k) for k in ("id","primaryDomain","provider","acmeAccountId","keyType")}
        payload.update({k:cert.get(k) or "" for k in ("description","dir","nameserver1","nameserver2","nodes")})
        payload.update({k:bool(cert.get(k)) for k in ("disableCNAME","skipDNS","pushDir","execShell","pushNode")})
        payload.update({"autoRenew":True,"otherDomains":"","apply":False,"shell":""})
        a.request("POST","/websites/ssl/update",payload)
    cert=a.request("GET",f"/websites/ssl/{CERT}")
    require(cert.get("autoRenew") is True,"renewal not confirmed")
    a.request("POST",f"/websites/{SITE}/https",{"websiteId":SITE,"enable":True,"websiteSSLId":CERT,"type":"existed","httpConfig":"HTTPToHTTPS","SSLProtocol":["TLSv1.2","TLSv1.3"],"algorithm":"ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384","hsts":True,"hstsIncludeSubDomains":False,"httpsPorts":[443],"http3":False})
    current=a.request("GET",f"/websites/{SITE}/https")
    require(current.get("enable") is True and current.get("httpConfig")=="HTTPToHTTPS","TLS config not confirmed")
    eventually(lambda:status("/asaadmin",False)==301,"redirect not ready")
    eventually(lambda:status("/asaadmin") in (502,503),"TLS sink not ready")
    print("CERT_RENEW_TLS_REDIRECT_PASS",cert["expireDate"])
    try:
        a.request("POST","/websites/proxies/file",{"websiteID":SITE,"name":"root","content":proxy})
        eventually(lambda:status("/asaadmin")==200,"private proxy unavailable")
        require(status("/asaadmin",False)==301,"HTTP redirect regressed")
        print("PRIVATE_HTTPS_PROXY_LOCAL_PASS")
    except BaseException:
        a.request("POST","/websites/proxies/file",{"websiteID":SITE,"name":"root","content":"location / { return 503; }\n"})
        print("NEW_SITE_QUARANTINED",file=sys.stderr)
        raise
if __name__=="__main__":
    main()
