#!/usr/bin/env python3
"""Activate only H03's dedicated AI MCP HTTPS vhost through the 1Panel API.
Plan by default; fail closed to a sink if a post-activation check fails.
Uses the existing locally authorized panel publisher client; never logs keys.
"""
import argparse
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

DOMAIN = "ai-mcp.asa-lab.ru"
SITE_ID = 13
CERT_ID = 12
H03 = "admins-MS-7D22"
EXPECTED_IP = "94.29.44.211"
TUNNEL = "http://127.0.0.1:39460"
SINK = "http://127.0.0.1:1"
PUBLISHER = Path("/opt/server-settings/panel-domain-publisher-061d8d6")
KEY_FILE = "/etc/server-settings/panel-domain-publisher.key"

PROXY = """location ^~ / {
    proxy_pass http://127.0.0.1:39460;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Port 443;
    proxy_set_header Connection "";
    proxy_buffering off;
    proxy_request_buffering off;
    proxy_cache off;
    proxy_read_timeout 600s;
    proxy_send_timeout 600s;
    add_header Strict-Transport-Security "max-age=31536000" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "no-referrer" always;
}
"""
QUARANTINE = "location ^~ / { return 503; }\n"

def need(ok, label):
    if not ok:
        raise RuntimeError(label)

def api_client():
    need(os.geteuid() == 0 and socket.gethostname() == H03, "wrong H03 identity")
    for p in (PUBLISHER, PUBLISHER / "panelctl.py", PUBLISHER / "publish-panel-https.py", Path(KEY_FILE)):
        st = p.lstat()
        need(not p.is_symlink() and st.st_uid == 0 and not st.st_mode & 0o022, "untrusted publisher file")
    sys.path.insert(0, str(PUBLISHER))
    from panelctl import read_api_key
    spec = importlib.util.spec_from_file_location("publisher", PUBLISHER / "publish-panel-https.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.LoopbackPanelAPI(read_api_key(KEY_FILE))

def curl(path, tls=True, invalid=False):
    scheme = "https" if tls else "http"
    port = 443 if tls else 80
    args = ["curl", "--noproxy", "*", "-sS", "--max-time", "12",
            "--resolve", f"{DOMAIN}:{port}:127.0.0.1",
            "-w", "\n%{http_code}", f"{scheme}://{DOMAIN}{path}"]
    if invalid:
        args += ["-H", "Authorization: Bearer invalid"]
    out = subprocess.check_output(args, text=True)
    body, status = out.rsplit("\n", 1)
    return int(status), body

def eventually(check, label):
    for _ in range(12):
        try:
            if check():
                return
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        time.sleep(1)
    raise RuntimeError(label)

def check_metadata(body, field, expected):
    value = json.loads(body).get(field, "")
    need(value.rstrip("/") == expected.rstrip("/"), "OAuth metadata identity mismatch")

def check_tunnel():
    for path, field, expected in (
        ("/.well-known/oauth-authorization-server", "issuer", f"https://{DOMAIN}"),
        ("/.well-known/oauth-protected-resource/mcp", "resource", f"https://{DOMAIN}/mcp"),
    ):
        with urllib.request.urlopen(TUNNEL + path, timeout=5) as r:
            need(r.status == 200, "private metadata unavailable")
            check_metadata(r.read(), field, expected)
    for headers in ({}, {"Authorization": "Bearer invalid"}):
        try:
            urllib.request.urlopen(urllib.request.Request(TUNNEL+"/mcp", headers=headers), timeout=5)
        except urllib.error.HTTPError as e:
            need(e.code == 401, "private MCP auth rejection mismatch")
        else:
            raise RuntimeError("private MCP missing authorization enforcement")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    api = api_client()
    sites = api.request("POST", "/websites/search", {"page":1,"pageSize":100,"order":"null","orderBy":"created_at"})["items"]
    sites = [s for s in sites if s.get("primaryDomain") == DOMAIN]
    need(len(sites)==1 and sites[0].get("id")==SITE_ID and sites[0].get("alias")==DOMAIN and sites[0].get("type")=="proxy", "unexpected site")
    proxies = api.request("POST","/websites/proxies",{"id":SITE_ID})
    need(len(proxies)==1 and proxies[0].get("name")=="root" and proxies[0].get("match")=="/" and proxies[0].get("proxyPass")==SINK, "unexpected staging proxy")
    cert = api.request("GET", f"/websites/ssl/{CERT_ID}")
    need(cert.get("id")==CERT_ID and cert.get("primaryDomain")==DOMAIN and cert.get("provider")=="http" and cert.get("status")=="ready", "unexpected certificate")
    need(not any(cert.get(k) for k in ("pushDir","execShell","pushNode","domains","otherDomains")), "unexpected certificate side effects/domains")
    expiry = dt.datetime.fromisoformat(cert["expireDate"].replace("Z","+00:00"))
    need(expiry > dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=1), "certificate expiry")
    need(set(socket.gethostbyname_ex(DOMAIN)[2])=={EXPECTED_IP}, "DNS mismatch")
    check_tunnel()
    if not args.apply:
        print("PLAN_OK; site=13 cert=12; no changes")
        return
    if not cert.get("autoRenew"):
        payload = {k:cert.get(k) for k in ("id","primaryDomain","provider","acmeAccountId","keyType")}
        payload.update({k:cert.get(k) or "" for k in ("description","dir","nameserver1","nameserver2","nodes")})
        payload.update({k:bool(cert.get(k)) for k in ("disableCNAME","skipDNS","pushDir","execShell","pushNode")})
        payload.update({"autoRenew":True,"otherDomains":"","apply":False,"shell":""})
        api.request("POST","/websites/ssl/update",payload)
    cert = api.request("GET", f"/websites/ssl/{CERT_ID}")
    need(cert.get("autoRenew") is True and cert.get("status")=="ready", "auto-renew not confirmed")
    print("CERT_AUTORENEW_PASS", cert["expireDate"])
    https = {"websiteId":SITE_ID,"enable":True,"websiteSSLId":CERT_ID,"type":"existed","httpConfig":"HTTPToHTTPS",
             "SSLProtocol":["TLSv1.2","TLSv1.3"],"algorithm":"ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384",
             "hsts":True,"hstsIncludeSubDomains":False,"httpsPorts":[443],"http3":False}
    api.request("POST", f"/websites/{SITE_ID}/https", https)
    current = api.request("GET",f"/websites/{SITE_ID}/https")
    need(current.get("enable") is True and current.get("httpConfig")=="HTTPToHTTPS", "HTTPS configuration not confirmed")
    eventually(lambda: curl("/mcp",False)[0] in (301,302,307,308),"HTTP redirect not confirmed")
    eventually(lambda: curl("/mcp")[0] in (502,503),"TLS sink not confirmed")
    print("TLS_AND_REDIRECT_PASS")
    try:
        api.request("POST","/websites/proxies/file",{"websiteID":SITE_ID,"name":"root","content":PROXY})
        eventually(lambda: curl("/.well-known/oauth-authorization-server")[0] == 200, "TLS OAuth reload not confirmed")
        for path, field, expected in (
            ("/.well-known/oauth-authorization-server","issuer",f"https://{DOMAIN}"),
            ("/.well-known/oauth-protected-resource/mcp","resource",f"https://{DOMAIN}/mcp"),
        ):
            status, body = curl(path)
            need(status==200, "TLS OAuth discovery unavailable")
            check_metadata(body,field,expected)
        need(curl("/mcp")[0]==401 and curl("/mcp",invalid=True)[0]==401, "TLS MCP auth enforcement failure")
        need(curl("/mcp",False)[0] in (301,302,307,308),"HTTP redirect regression")
        print("H03_HTTPS_OAUTH_PATH_PASS")
    except BaseException:
        api.request("POST","/websites/proxies/file",{"websiteID":SITE_ID,"name":"root","content":QUARANTINE})
        print("QUARANTINED_NEW_SITE",file=sys.stderr)
        raise

if __name__=="__main__":
    main()
