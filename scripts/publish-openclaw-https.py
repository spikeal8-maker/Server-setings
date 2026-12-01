#!/usr/bin/env python3
"""H03 native 1Panel HTTPS site for H04 OpenClaw. Gateway token stays mandatory.
First prepare quarantined site and certificate, then activate only after
verified H04 route and origin, TLS, and authentication checks. No other sites.
"""
import argparse, datetime, importlib.util, json, os, re, socket, subprocess, sys, time
from pathlib import Path
DOMAIN="openclaw.asa-lab.ru"
HOST="admins-MS-7D22"
UPSTREAM="http://100.107.107.119:18789"
STATE=Path("/var/lib/server-settings/openclaw-public-20261201")
PUBLISHER=Path("/opt/server-settings/panel-domain-publisher-061d8d6")
KEY=Path("/etc/server-settings/panel-domain-publisher.key")
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def client():
    need(os.geteuid()==0 and socket.gethostname()==HOST,"wrong host")
    for p in (PUBLISHER,PUBLISHER/"panelctl.py",PUBLISHER/"publish-panel-https.py",KEY):
        st=p.lstat()
        need(st.st_uid==0 and not p.is_symlink() and not st.st_mode&0o022,"untrusted API client")
    sys.path.insert(0,str(PUBLISHER))
    from panelctl import read_api_key, websites, certificates
    spec=importlib.util.spec_from_file_location("publisher",PUBLISHER/"publish-panel-https.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    m.DOMAIN=DOMAIN
    m.ALIAS=DOMAIN
    return m.LoopbackPanelAPI(read_api_key(str(KEY))),m,websites,certificates
PROXY="""location ^~ / {
    proxy_pass http://100.107.107.119:18789;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
    proxy_buffering off;
    add_header Strict-Transport-Security "max-age=31536000" always;
    add_header Referrer-Policy "no-referrer" always;
    add_header X-Content-Type-Options "nosniff" always;
}
"""
def local_request(path,https=True):
    scheme,port=("https",443) if https else ("http",80)
    p=subprocess.run(["curl","--noproxy","*","-sS","--max-time","8","--resolve",f"{DOMAIN}:{port}:127.0.0.1","-w","\n%{http_code}",f"{scheme}://{DOMAIN}{path}"],text=True,capture_output=True,timeout=12)
    need(p.returncode==0,"local HTTPS request failed")
    body,code=p.stdout.rsplit("\n",1)
    return int(code),body
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=["prepare","activate","rollback"])
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    a,m,websites,certificates=client()
    need(set(socket.gethostbyname_ex(DOMAIN)[2])=={"94.29.44.211"},"DNS mismatch")
    site=m.find_site(a)
    if not args.apply:
        print("PLAN",args.stage,"site",bool(site),"native gateway token preserved");return
    if args.stage=="prepare":
        print(json.dumps(m.deploy(a,"prepare",True,2,"94.29.44.211")),flush=True)
        return
    need(site is not None,"prepare site first")
    row=m.proxy_record(a,site["id"])
    if args.stage=="rollback":
        m.configure_proxy(a,site,False)
        print("OPENCLAW_PROXY_QUARANTINED");return
    rows=[r for r in certificates(a) if r.get("primaryDomain")==DOMAIN]
    need(len(rows)==1 and rows[0].get("status")=="ready" and rows[0].get("autoRenew") is True,"certificate not ready")
    cert=rows[0]
    need(datetime.datetime.fromisoformat(cert["expireDate"].replace("Z","+00:00"))>datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=1),"invalid expiry")
    p=subprocess.run(["curl","--noproxy","*","-fsS","--max-time","8",UPSTREAM+"/healthz"],capture_output=True,timeout=12)
    need(p.returncode==0,"H04 private route not ready")
    os.umask(0o077)
    need(not STATE.is_symlink(),"unsafe rollback directory")
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    prior=STATE/"prior-proxy.conf"
    need(not prior.exists(),"prior publication exists; reconcile")
    prior.write_text(row["content"])
    a.request("POST",f"/websites/{site['id']}/https",{"websiteId":site["id"],"enable":True,"websiteSSLId":cert["id"],"type":"existed","httpConfig":"HTTPToHTTPS","SSLProtocol":["TLSv1.2","TLSv1.3"],"algorithm":"ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384","hsts":True,"hstsIncludeSubDomains":False,"httpsPorts":[443],"http3":False})
    current=a.request("GET",f"/websites/{site['id']}/https")
    need(current.get("enable") is True and current.get("httpConfig")=="HTTPToHTTPS","TLS config not accepted")
    try:
        a.request("POST","/websites/proxies/file",{"websiteID":site["id"],"name":row["name"],"content":PROXY})
        time.sleep(2)
        code,html=local_request("/")
        need(code==200 and "openclaw" in html.lower(),"dashboard not served")
        need(local_request("/",False)[0] in (301,308),"HTTP redirect not confirmed")
        need(local_request("/healthz")[0]==200,"gateway health not ready")
        # A harmless protected RPC endpoint; absence of credentials must fail.
        code,_=local_request("/control-ui-config.json")
        need(code in (401,403),"anonymous gateway configuration not denied; quarantine")
        print("OPENCLAW_HTTPS_PASS",{"site_id":site["id"],"cert_id":cert["id"],"expiry":cert["expireDate"],"auto_renew":cert["autoRenew"],"anonymous_config_http":code},flush=True)
    except BaseException:
        m.configure_proxy(a,site,False)
        raise
if __name__=="__main__":main()
