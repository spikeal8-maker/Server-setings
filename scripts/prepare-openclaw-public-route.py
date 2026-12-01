#!/usr/bin/env python3
"""Permit only the exact HTTPS origin and stage private Tailnet transport.
Native OpenClaw token and device pairing remain mandatory. No Funnel, no
trusted-proxy identity mode, no public host port. Only OpenClaw may restart.
"""
import argparse, importlib.util, json, os, socket, subprocess, time, urllib.request
from pathlib import Path
HOST="asa-ai-server"
DOMAIN="openclaw.asa-lab.ru"
NAME="asa-openclaw"
STATE=Path("/var/lib/asa-ai-host-baseline/openclaw-public-20261201")
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def inspect(n):
    return json.loads(subprocess.check_output(["docker","inspect",n]))[0]
def health():
    try:
        with urllib.request.urlopen("http://127.0.0.1:18789/healthz",timeout=4) as r:
            return r.status==200
    except Exception:return False
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    need(socket.gethostname()==HOST and os.geteuid()==0,"wrong host")
    spec=importlib.util.spec_from_file_location("panel","/srv/asa-ai/config/ai-server-1panel-compose.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m); p=m.Panel()
    rows=(p.post("/ai/agents/search",{"page":1,"pageSize":20,"info":""}) or {}).get("items") or []
    need(len(rows)==1 and rows[0]["id"]==1 and rows[0]["name"]==NAME and rows[0]["baseUrl"]=="http://asa-llama-llama-1:8080/v1","agent identity mismatch")
    a=inspect(NAME)
    need(a["State"]["Running"] and a["HostConfig"]["PortBindings"]=={"18789/tcp":[{"HostIp":"127.0.0.1","HostPort":"18789"}]} and health(),"agent not ready")
    other={n:inspect(n)["State"]["StartedAt"] for n in ("asa-llama-llama-1","asa-comfyui-comfyui-1")}
    raw=p.post("/ai/agents/config-file/get",{"agentId":1})["content"]
    conf=json.loads(raw);gateway=conf["gateway"];auth=gateway["auth"];ui=gateway["controlUi"]
    need(auth.get("mode")=="token" and bool(auth.get("token")),"native token required")
    need(not ui.get("dangerouslyDisableDeviceAuth") and not ui.get("dangerouslyAllowHostHeaderOriginFallback"),"unsafe existing device/origin settings")
    need(conf.get("agents",{}).get("defaults",{}).get("model",{}).get("primary")=="custom/qwen3.8:27b","model changed")
    old_serve=subprocess.check_output(["tailscale","serve","status"],text=True)
    need("18789" not in old_serve and "8080" in old_serve and "8188" in old_serve,"unexpected existing Serve config")
    ui["allowedOrigins"]=list(dict.fromkeys(ui.get("allowedOrigins",[])+["https://"+DOMAIN]))
    auth["allowTailscale"]=False
    auth["rateLimit"]={"maxAttempts":10,"windowMs":60000,"lockoutMs":300000,"exemptLoopback":False}
    print("PLAN_OPENCLAW_PRIVATE_ROUTE",DOMAIN,"native token and pairing unchanged; rate limit; exact origin",flush=True)
    if not args.apply:return
    os.umask(0o077)
    need(not STATE.is_symlink(),"unsafe rollback directory")
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    backup=STATE/"prior-openclaw.json"
    need(not backup.exists(),"previous backup exists; reconcile")
    backup.write_text(raw)
    (STATE/"prior-serve.txt").write_text(old_serve)
    published=False
    try:
        p.post("/ai/agents/config-file/update",{"agentId":1,"content":json.dumps(conf,ensure_ascii=False,indent=2)})
        # Wait for native application restart and confirm the exact config.
        time.sleep(3)
        for i in range(35):
            if health() and inspect(NAME)["State"]["Running"]:break
            time.sleep(2)
        else: raise RuntimeError("agent health failed after origin update")
        actual=json.loads(p.post("/ai/agents/config-file/get",{"agentId":1})["content"])
        need(actual["gateway"]["auth"]["mode"]=="token" and actual["gateway"]["auth"]["token"]==auth["token"],"auth changed")
        need(actual["gateway"]["controlUi"]["allowedOrigins"]==ui["allowedOrigins"],"origin mismatch")
        need(actual["gateway"]["auth"].get("rateLimit")==auth["rateLimit"],"rate limit mismatch")
        need(not actual["gateway"]["controlUi"].get("dangerouslyDisableDeviceAuth"),"device auth disabled")
        subprocess.run(["tailscale","serve","--bg","--tcp=18789","tcp://127.0.0.1:18789"],check=True,capture_output=True,timeout=20)
        published=True
        status=subprocess.check_output(["tailscale","serve","status"],text=True)
        need("18789 (tailnet only)" in status and "8080 (tailnet only)" in status and "8188 (tailnet only)" in status,"private Serve route check failed")
        need(all(inspect(n)["State"]["StartedAt"]==v for n,v in other.items()),"AI runtime unexpectedly restarted")
        print("OPENCLAW_PRIVATE_ROUTE_PASS",flush=True)
    except BaseException:
        if published:
            subprocess.run(["tailscale","serve","--tcp=18789","off"],check=False,capture_output=True,timeout=20)
        p.post("/ai/agents/config-file/update",{"agentId":1,"content":raw})
        raise
if __name__=="__main__":main()
