#!/usr/bin/env python3
"""Stage a separate H03 public-IP WSS/mTLS FRP transport, only to the H04 OAuth MCP.
Existing websites, tunnel, firewall, DNS, routers and school servers are not changed.
No secrets in output, Git, argv or API request bodies. New site stays a sink on failure.
"""
import argparse, hashlib, importlib.util, io, json, os, re, secrets, socket, stat, subprocess, sys, tarfile, time, tomllib, uuid
from pathlib import Path

H03="admins-MS-7D22"
H04="asa-ai-server"
DOMAIN="frp-h03.asa-lab.ru"
PUBLIC="94.29.44.211"
EDGE_NAME="asa-frp-wan-h03"
CLIENT_NAME="asa-frp-wan-h04-h03"
EDGE=Path("/srv/asa-frp-wan-h03")
CLIENT="/srv/asa-frp-wan-h04-h03"
FRPS="ghcr.io/fatedier/frps@sha256:48720c81f048e842f7f0b8053753c1a8514053d59d2dee8a953f67995de73a18"
FRPC="ghcr.io/fatedier/frpc@sha256:7a0a18bc9c83dc106a7e5213a890f521affdf90d595829c56b0ed8481377d50e"
SSH=["ssh","-i","/root/.ssh/asa-ai-server_ed25519","-o","IdentitiesOnly=yes","-o","StrictHostKeyChecking=yes","-o","BatchMode=yes","-o","ConnectTimeout=5","asa@192.168.1.11"]
BASE=Path("/opt/server-settings/panel-domain-publisher-061d8d6")
SINK="location ^~ / { return 503; }\n"
PROXY=r"""location ^~ / {
    if ($scheme != https) { return 403; }
    if ($ssl_client_verify != SUCCESS) { return 403; }
    if ($uri != "/~!frp") { return 404; }
    proxy_pass http://127.0.0.1:7002;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 180s;
    proxy_send_timeout 180s;
    proxy_buffering off;
    proxy_request_buffering off;
}
"""
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def run(argv,data=None,timeout=40):
    p=subprocess.run(argv,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    if p.returncode: raise RuntimeError("command failed: "+str(argv[0])+" exit="+str(p.returncode))
    return p.stdout
def h04(cmd,data=None,timeout=40):
    return run(SSH+["test \"$(hostname)\" = asa-ai-server && "+cmd],data,timeout)
def panel():
    for p in (BASE,BASE/"panelctl.py",BASE/"publish-panel-https.py",Path("/etc/server-settings/panel-domain-publisher.key")):
        s=p.lstat()
        need(not p.is_symlink() and s.st_uid==0 and not s.st_mode&0o022,"untrusted API helper")
    sys.path.insert(0,str(BASE))
    from panelctl import read_api_key
    spec=importlib.util.spec_from_file_location("publisher",BASE/"publish-panel-https.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    return m.LoopbackPanelAPI(read_api_key("/etc/server-settings/panel-domain-publisher.key"))
def call(p,route,body):
    return p.request("POST",route,body)
def sites(p):
    data=call(p,"/websites/search",{"page":1,"pageSize":100,"orderBy":"created_at","order":"null"})
    need(data["total"]==len(data.get("items") or []),"incomplete website list")
    return data["items"]
def compose_rows(p):
    data=call(p,"/containers/compose/search",{"page":1,"pageSize":100,"name":"","orderBy":"created_at","order":"null"})
    need(data["total"]==len(data.get("items") or []),"incomplete compose list")
    return data["items"]
def compose(name,image,role,path):
    return f"""name: {name}
services:
  {role}:
    image: {image}
    command: ["-c", "/run/frp/{role}.toml"]
    user: "65532:65532"
    restart: unless-stopped
    network_mode: host
    read_only: true
    cap_drop: ["ALL"]
    security_opt: ["no-new-privileges:true"]
    pids_limit: 64
    mem_limit: 128m
    volumes:
      - "{path}/runtime:/run/frp:ro"
    logging:
      driver: json-file
      options: {{max-size: "5m", max-file: "3"}}
"""
def compose_req(name,content):
    return {"taskID":str(uuid.uuid4()),"name":name,"dirName":name,"from":"edit","file":content,"path":"","template":0,"env":"","forcePull":False}
def wait(fn,label,attempts=25):
    for _ in range(attempts):
        try:
            if fn():return
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):pass
        time.sleep(1)
    raise RuntimeError(label)
def curl_status(url,extra=()):
    return run(["curl","--noproxy","*","-sS","--max-time","5","-o","/dev/null","-w","%{http_code}",*extra,url],timeout=8).decode()
def existing_baseline():
    return {
        "mcp":curl_status("https://ai-mcp.asa-lab.ru/mcp",["--resolve","ai-mcp.asa-lab.ru:443:127.0.0.1"]),
        "legacy":curl_status("http://127.0.0.1:39460/mcp"),
        "test":curl_status("https://test.asa-lab.ru/health/ready",["--resolve","test.asa-lab.ru:443:127.0.0.1"])
    }
def vhost(p,site):
    d=p.request("GET",f"/websites/{site}/config/openresty")
    need(d.get("name")==DOMAIN+".conf","unexpected site file")
    return d["content"]
def proxy_set(p,site,content):
    call(p,"/websites/proxies/file",{"websiteID":site,"name":"root","content":content})
def checked_preflight(p, resume=False):
    need(os.geteuid()==0 and socket.gethostname()==H03,"wrong H03 identity")
    need(h04("hostname").strip()==H04.encode(),"wrong H04 identity")
    if not resume:
        need(not EDGE.exists() and not EDGE.is_symlink(),"existing edge state")
        h04(f"sudo -n test ! -e {CLIENT} && sudo -n test ! -L {CLIENT}")
    else:
        need(not (EDGE/"site-id.txt").exists(),"site stage already started")
    need(not any(x.get("primaryDomain")==DOMAIN or x.get("alias")==DOMAIN for x in sites(p)),"site already exists")
    need(not any(x.get("name")==EDGE_NAME for x in compose_rows(p)),"edge project already exists")
    listeners=run(["ss","-lntH"]).decode()
    need(not re.search(r":(?:7002|39461)\s",listeners),"reserved port occupied")
    run(["docker","image","inspect",FRPS])
    h04("sudo -n docker image inspect "+FRPC+" >/dev/null")
    need(existing_baseline()=={"mcp":"401","legacy":"401","test":"200"},"existing paths not healthy")
    print("PREFLIGHT_PASS",flush=True)
def prepare_material():
    os.umask(0o077)
    EDGE.mkdir(mode=0o700)
    for name in ("runtime","ca"): (EDGE/name).mkdir(mode=0o700)
    ca=EDGE/"ca"
    def openssl(*args):run(["openssl",*map(str,args)],timeout=35)
    openssl("req","-x509","-newkey","rsa:3072","-nodes","-days","1095","-sha256","-subj","/CN=ASA-H03-FRP-WAN-CA","-addext","basicConstraints=critical,CA:TRUE,pathlen:0","-addext","keyUsage=critical,keyCertSign,cRLSign","-keyout",ca/"ca.key","-out",ca/"ca.crt")
    openssl("req","-new","-newkey","rsa:3072","-nodes","-subj","/CN="+DOMAIN,"-keyout",ca/"server.key","-out",ca/"server.csr")
    (ca/"server.ext").write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:"+DOMAIN+"\n")
    openssl("x509","-req","-in",ca/"server.csr","-CA",ca/"ca.crt","-CAkey",ca/"ca.key","-CAcreateserial","-days","365","-sha256","-extfile",ca/"server.ext","-out",ca/"server.crt")
    h04(f"sudo -n install -d -m 0700 {CLIENT} {CLIENT}/runtime")
    h04(f"sudo -n sh -c 'umask 077; openssl req -new -newkey rsa:3072 -nodes -subj /CN=ASA-H04-WAN-CLIENT -keyout {CLIENT}/runtime/client.key -out {CLIENT}/client.csr >/dev/null 2>&1'")
    (ca/"client.csr").write_bytes(h04(f"sudo -n cat {CLIENT}/client.csr"))
    (ca/"client.ext").write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n")
    openssl("x509","-req","-in",ca/"client.csr","-CA",ca/"ca.crt","-CAkey",ca/"ca.key","-CAcreateserial","-days","365","-sha256","-extfile",ca/"client.ext","-out",ca/"client.crt")
    openssl("verify","-CAfile",ca/"ca.crt","-purpose","sslserver",ca/"server.crt")
    openssl("verify","-CAfile",ca/"ca.crt","-purpose","sslclient",ca/"client.crt")
    token=secrets.token_hex(32).encode()+b"\n"
    runtime=EDGE/"runtime"
    (runtime/"auth.token").write_bytes(token)
    (runtime/"frps.toml").write_text('''bindAddr = "127.0.0.1"
bindPort = 7002
proxyBindAddr = "127.0.0.1"
allowPorts = [{ single = 39461 }]
auth.method = "token"
auth.tokenSource.type = "file"
auth.tokenSource.file.path = "/run/frp/auth.token"
auth.additionalScopes = ["HeartBeats", "NewWorkConns"]
transport.tls.force = false
log.to = "console"
log.level = "info"
''')
    cfg=f'''serverAddr = "{PUBLIC}"
serverPort = 443
loginFailExit = false
transport.protocol = "wss"
transport.tls.enable = true
transport.tls.serverName = "{DOMAIN}"
transport.tls.trustedCaFile = "/run/frp/ca.crt"
transport.tls.certFile = "/run/frp/client.crt"
transport.tls.keyFile = "/run/frp/client.key"
auth.method = "token"
auth.tokenSource.type = "file"
auth.tokenSource.file.path = "/run/frp/auth.token"
auth.additionalScopes = ["HeartBeats", "NewWorkConns"]
log.to = "console"
log.level = "info"
[[proxies]]
name = "asa-h04-wan-oauth"
type = "tcp"
localIP = "127.0.0.1"
localPort = 39450
remotePort = 39461
'''
    b=io.BytesIO()
    with tarfile.open(fileobj=b,mode="w") as archive:
        for name,content in {"ca.crt":(ca/"ca.crt").read_bytes(),"client.crt":(ca/"client.crt").read_bytes(),"auth.token":token,"frpc.toml":cfg.encode()}.items():
            f=tarfile.TarInfo(name);f.mode=0o600;f.size=len(content);archive.addfile(f,io.BytesIO(content))
    h04(f"sudo -n tar -xf - -C {CLIENT}/runtime --no-same-owner --no-same-permissions",b.getvalue())
    for item in [runtime,*runtime.iterdir()]:
        os.chown(item,65532,65532);os.chmod(item,0o700 if item.is_dir() else 0o600)
    h04(f"sudo -n chown -R 65532:65532 {CLIENT}/runtime && sudo -n chmod 0700 {CLIENT}/runtime && sudo -n sh -c 'chmod 0600 {CLIENT}/runtime/*'")
    print("SCOPED_CERTIFICATES_AND_CONFIGS_READY",flush=True)
def validate_material():
    """Only resume the exact pre-edge material state; no overwrite or key regeneration."""
    def check_path(p,uid,mode,directory=False):
        s=p.lstat()
        need(not p.is_symlink() and (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)) and s.st_uid==uid and s.st_gid==uid and stat.S_IMODE(s.st_mode)==mode,"unsafe stage metadata")
    check_path(EDGE,0,0o700,True)
    check_path(EDGE/"ca",0,0o700,True)
    check_path(EDGE/"runtime",65532,0o700,True)
    ca=EDGE/"ca"
    for name in ("ca.crt","ca.key","client.crt","client.csr","server.crt","server.key","server.csr"):
        check_path(ca/name,0,0o600)
    for name in ("auth.token","frps.toml"):
        check_path(EDGE/"runtime"/name,65532,0o600)
    for role,filename in (("sslserver","server.crt"),("sslclient","client.crt")):
        run(["openssl","verify","-CAfile",str(ca/"ca.crt"),"-purpose",role,str(ca/filename)])
    need(run(["openssl","x509","-in",str(ca/"server.crt"),"-noout","-checkhost",DOMAIN]).decode().find("does match")>=0,"wrong server cert hostname")
    need(run(["openssl","x509","-in",str(ca/"server.crt"),"-pubkey","-noout"])==run(["openssl","pkey","-in",str(ca/"server.key"),"-pubout"]),"server cert key mismatch")
    cfg=tomllib.loads((EDGE/"runtime"/"frps.toml").read_text())
    need(cfg.get("bindAddr")=="127.0.0.1" and cfg.get("bindPort")==7002 and cfg.get("proxyBindAddr")=="127.0.0.1" and cfg.get("allowPorts")==[{"single":39461}] and cfg.get("auth",{}).get("method")=="token","server route drift")
    need(re.fullmatch(rb"[0-9a-f]{64}\n",(EDGE/"runtime"/"auth.token").read_bytes()) is not None,"token format mismatch")
    remote=r'''import hashlib,json,os,stat,subprocess,tomllib
from pathlib import Path
p=Path("/srv/asa-frp-wan-h04-h03")
def ck(x,u,m,d=False):
 s=x.lstat()
 assert not x.is_symlink() and (stat.S_ISDIR(s.st_mode) if d else stat.S_ISREG(s.st_mode)) and s.st_uid==u and s.st_gid==u and stat.S_IMODE(s.st_mode)==m
ck(p,0,0o700,True)
p=p/"runtime"
ck(p,65532,0o700,True)
for x in ["auth.token","ca.crt","client.crt","client.key","frpc.toml"]:ck(p/x,65532,0o600)
cfg=tomllib.loads((p/"frpc.toml").read_text())
assert cfg["serverAddr"]=="94.29.44.211" and cfg["serverPort"]==443 and cfg["transport"]["protocol"]=="wss" and cfg["transport"]["tls"]["serverName"]=="frp-h03.asa-lab.ru"
assert cfg["proxies"]==[{"name":"asa-h04-wan-oauth","type":"tcp","localIP":"127.0.0.1","localPort":39450,"remotePort":39461}]
assert cfg["auth"]["method"]=="token"
assert subprocess.check_output(["openssl","x509","-in",str(p/"client.crt"),"-pubkey","-noout"])==subprocess.check_output(["openssl","pkey","-in",str(p/"client.key"),"-pubout"])
print(json.dumps({x:hashlib.sha256((p/x).read_bytes()).hexdigest() for x in ["auth.token","ca.crt","client.crt"]}))
'''
    import shlex
    remote_hashes=json.loads(h04("sudo -n python3 -c "+shlex.quote(remote)))
    expected={"auth.token":EDGE/"runtime"/"auth.token","ca.crt":ca/"ca.crt","client.crt":ca/"client.crt"}
    need(remote_hashes=={x:hashlib.sha256(p.read_bytes()).hexdigest() for x,p in expected.items()},"certificate/token transfer mismatch")
    print("MATERIAL_RESUME_VALIDATED",flush=True)

def activate_edge(p):
    data=compose_req(EDGE_NAME,compose(EDGE_NAME,FRPS,"frps",str(EDGE)))
    need(call(p,"/containers/compose/test",data) is True,"edge compose validation failed")
    call(p,"/containers/compose",data)
    wait(lambda:any(x.get("name")==EDGE_NAME and x.get("createdBy")=="1Panel" and x.get("runningCount")==1 for x in compose_rows(p)),"native edge compose not running")
    listeners=run(["ss","-lntH"]).decode()
    need(re.search(r"127\.0\.0\.1:7002\s",listeners) and not re.search(r"(?:0\.0\.0\.0|\[::\]|\*):7002\s",listeners),"unexpected FRPS bind")
    groups=call(p,"/groups/search",{"type":"website"})
    group=[g for g in groups if g.get("isDefault")]
    need(len(group)==1,"default website group mismatch")
    call(p,"/websites",{"domains":[{"domain":DOMAIN,"port":80,"ssl":False}],"alias":DOMAIN,"type":"proxy","websiteGroupId":group[0]["id"],"proxy":"http://127.0.0.1:1","appType":"new"})
    found=[x for x in sites(p) if x.get("primaryDomain")==DOMAIN and x.get("alias")==DOMAIN]
    need(len(found)==1,"new site not unique")
    site=found[0]["id"]
    (EDGE/"site-id.txt").write_text(str(site)+"\n")
    proxy_set(p,site,SINK)
    ca=EDGE/"ca"
    call(p,"/websites/ssl/upload",{"type":"local","privateKeyPath":str(ca/"server.key"),"certificatePath":str(ca/"server.crt"),"sslID":0,"description":"ASA H03 FRP WAN dedicated private CA","pushNode":False,"nodes":""})
    certs=call(p,"/websites/ssl/search",{"page":1,"pageSize":100,"domain":DOMAIN,"acmeAccountID":"","orderBy":"created_at","order":"null"})
    matches=[c for c in certs.get("items") or [] if c.get("primaryDomain")==DOMAIN and c.get("description")=="ASA H03 FRP WAN dedicated private CA"]
    need(len(matches)==1,"imported certificate not unique")
    cert=matches[0]["id"]
    call(p,f"/websites/{site}/https",{"websiteId":site,"enable":True,"websiteSSLId":cert,"type":"existed","httpConfig":"HTTPSOnly","SSLProtocol":["TLSv1.2","TLSv1.3"],"algorithm":"ECDHE-RSA-AES128-GCM-SHA256:ECDHE-RSA-AES256-GCM-SHA384","hsts":False,"hstsIncludeSubDomains":False,"httpsPorts":[443],"http3":False})
    cur=p.request("GET",f"/websites/{site}/https")
    need(cur.get("enable") is True and cur.get("httpConfig")=="HTTPSOnly","HTTPS state mismatch")
    original=vhost(p,site)
    need(original.count("server {")==1 and "server_name "+DOMAIN in original and "ssl_verify_client" not in original and "/www/sites/"+DOMAIN+"/" in original,"unexpected fresh vhost")
    (EDGE/"original-site.conf").write_text(original)
    capath=Path("/opt/1panel/www/sites")/DOMAIN/"ssl"/"frp-client-ca.crt"
    need(capath.parent.is_dir() and not capath.exists() and not capath.is_symlink(),"unexpected CA location")
    capath.write_bytes((ca/"ca.crt").read_bytes());os.chmod(capath,0o644)
    conf=original.replace("server {","server {\n    ssl_client_certificate /www/sites/"+DOMAIN+"/ssl/frp-client-ca.crt;\n    ssl_verify_client on;\n    ssl_verify_depth 1;",1)
    call(p,"/websites/nginx/update",{"id":site,"content":conf})
    need("ssl_verify_client on;" in vhost(p,site),"mTLS native readback failed")
    wait(lambda:curl_status("https://"+DOMAIN+"/",["--resolve",DOMAIN+":443:127.0.0.1","--cacert",str(ca/"ca.crt")]) in ("400","403"),"missing client certificate not rejected",10)
    proxy_set(p,site,PROXY)
    need(existing_baseline()=={"mcp":"401","legacy":"401","test":"200"},"existing path regression")
    print("NEW_NATIVE_EDGE_MTLS_PASS",site,cert,flush=True)
    return site
def activate_client():
    payload=compose_req(CLIENT_NAME,compose(CLIENT_NAME,FRPC,"frpc",CLIENT))
    remote="""import importlib.util,json,sys,time
spec=importlib.util.spec_from_file_location('panel','/srv/asa-ai/config/ai-server-1panel-compose.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);p=m.Panel()
req=json.load(sys.stdin)
assert not any(x['name']==req['name'] for x in p.inventory())
assert p.post('/containers/compose/test',req) is True
p.post('/containers/compose',req)
for i in range(25):
 rows=[x for x in p.inventory() if x['name']==req['name'] and x['createdBy']=='1Panel']
 if len(rows)==1 and any(c.get('state')=='running' for c in rows[0]['containers']):
  print('NATIVE_CLIENT_RUNNING');break
 time.sleep(1)
else: raise RuntimeError('native client not running')
"""
    # Source is non-secret; send request as stdin. Private keys never leave runtime files.
    import shlex
    print(h04("sudo -n python3 -c "+shlex.quote(remote),json.dumps(payload).encode(),timeout=55).decode().strip(),flush=True)
    wait(lambda:curl_status("http://127.0.0.1:39461/mcp")=="401","new FRP proxy unavailable")
    meta=json.loads(run(["curl","--noproxy","*","-fsS","--max-time","5","http://127.0.0.1:39461/.well-known/oauth-protected-resource/mcp"]))
    need(meta["resource"]=="https://ai-mcp.asa-lab.ru/mcp","wrong tunneled resource")
    need(curl_status("http://127.0.0.1:39461/mcp",["-H","Authorization: Bearer invalid"])=="401","negative OAuth check failed")
    lines=h04("sudo -n ss -tnpH | grep frpc").decode()
    need(re.search(r"ESTAB.*94\.29\.44\.211:443",lines),"direct public FRPC session not confirmed")
    route=h04("ip -4 route get "+PUBLIC).decode()
    need("dev enp3s0" in route and "tailscale0" not in route,"wrong WAN route")
    print("PUBLIC_IP_FRP_MTLS_AND_MCP_PASS",flush=True)
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--resume-material",action="store_true")
    args=parser.parse_args()
    p=panel()
    checked_preflight(p,args.resume_material)
    if args.resume_material: validate_material()
    if not args.apply:
        print("PLAN_ONLY",DOMAIN,EDGE_NAME,CLIENT_NAME)
        return
    site=None
    try:
        if not args.resume_material: prepare_material()
        site=activate_edge(p)
        activate_client()
        need(existing_baseline()=={"mcp":"401","legacy":"401","test":"200"},"existing path regression")
        print("H03_INDEPENDENT_TRANSPORT_STAGE_PASS; production routes unchanged")
    except BaseException:
        f=EDGE/"site-id.txt"
        if site is None and f.is_file():site=int(f.read_text())
        if site is not None:
            try:proxy_set(p,site,SINK);print("NEW_SITE_QUARANTINED",flush=True)
            except Exception:print("QUARANTINE_UNKNOWN_REQUIRES_RECONCILIATION",flush=True)
        print("STAGE_FAILED; preserve private state; do not retry blindly",flush=True)
        raise
if __name__=="__main__":
    main()
