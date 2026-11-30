#!/usr/bin/env python3
"""Attach the native OpenClaw app to the existing llama Compose network.
Only the agent app may be recreated. No llama restart, no host firewall change.
Use the official 1Panel app parameter update and account sync API.
"""
import argparse, importlib.util, json, os, socket, time, hashlib, urllib.request, subprocess
from pathlib import Path
import yaml

HOST="asa-ai-server"
NAME="asa-openclaw"
NETWORK="asa-llama_default"
MODEL="qwen3.8:27b"
OLD="http://100.107.107.119:8080/v1"
NEW="http://asa-llama-llama-1:8080/v1"

def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    need(socket.gethostname()==HOST and os.geteuid()==0,"wrong host")
    spec=importlib.util.spec_from_file_location("panel","/srv/asa-ai/config/ai-server-1panel-compose.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m); p=m.Panel()
    def get(path):
        stamp=str(int(time.time()))
        req=urllib.request.Request("http://127.0.0.1:19192/api/v2"+path,headers={"1Panel-Timestamp":stamp,"1Panel-Token":hashlib.md5(("1panel"+p.key+stamp).encode()).hexdigest()})
        with p.opener.open(req,timeout=10) as f:d=json.load(f)
        need(d.get("code") in (0,200),"API read failed")
        return d["data"]
    def inspect(name):
        return json.loads(subprocess.check_output(["docker","inspect",name]))[0]
    llama=inspect("asa-llama-llama-1")
    need(llama["State"]["Running"] and NETWORK in llama["NetworkSettings"]["Networks"],"llama network not running")
    start=llama["State"]["StartedAt"]
    a=inspect(NAME)
    need(a["State"]["Running"] and not a["HostConfig"]["Privileged"],"agent not running safely")
    need(a["HostConfig"]["PortBindings"]=={"18789/tcp":[{"HostIp":"127.0.0.1","HostPort":"18789"}]},"unexpected agent port")
    r=get("/apps/installed/params/2")
    need(r["appKey"]=="openclaw" and r["name"]==NAME and r["containerName"]==NAME and not r["allowPort"],"wrong native app")
    s=r["dockerCompose"]; graph=yaml.safe_load(s)
    need(set(graph["services"])=={"openclaw"},"unexpected service")
    networks=graph["services"]["openclaw"]["networks"]
    need(networks==["1panel-network"],"unexpected agent network configuration")
    need(set(graph["networks"])=={"1panel-network"},"unexpected root networks")
    params={x["key"]:x["value"] for x in r["params"]}
    # Preserve the existing locally generated gateway token; do not log it.
    need(params["BASE_URL"]==OLD and params["API_KEY"]=="local-llamacpp" and len(params["OPENCLAW_GATEWAY_TOKEN"])>=16,"unexpected agent parameters")
    graph["services"]["openclaw"]["networks"]={"1panel-network":{"gw_priority":1},NETWORK:{"gw_priority":0}}
    graph["networks"][NETWORK]={"external":True,"name":NETWORK}
    # Change only the agent network and keep every existing app parameter.
    req={"installId":2,"params":params,"advanced":True,"containerName":NAME,"allowPort":False,"specifyIP":"127.0.0.1","restartPolicy":"unless-stopped","cpuQuota":2,"memoryLimit":3,"memoryUnit":"G","pullImage":False,"editCompose":True,"dockerCompose":yaml.safe_dump(graph,sort_keys=False,allow_unicode=True)}
    print("PLAN_NATIVE_AGENT_NETWORK",NETWORK,"model",MODEL,flush=True)
    if not args.apply:return
    os.umask(0o077)
    d=Path("/var/lib/asa-ai-host-baseline/openclaw-private-network")
    d.mkdir(mode=0o700,parents=True,exist_ok=True)
    need(not d.is_symlink(),"backup symlink")
    old=d/"prior-compose.yaml"
    need(not old.exists(),"existing backup; reconcile before repeat")
    old.write_text(s)
    p.post("/apps/installed/params/update",req)
    # App update may restart only OpenClaw. Wait for actual network membership.
    for i in range(35):
        time.sleep(2)
        try:
            a=inspect(NAME)
            if a["State"]["Running"] and NETWORK in a["NetworkSettings"]["Networks"]:break
        except subprocess.CalledProcessError:pass
    else:raise RuntimeError("agent network not ready; reconcile app task")
    need(inspect("asa-llama-llama-1")["State"]["StartedAt"]==start,"llama unexpectedly restarted")
    probe=subprocess.run(["docker","exec",NAME,"node","-e","fetch('"+NEW+"/models',{signal:AbortSignal.timeout(6000)}).then(async r=>{let d=await r.json();if(!r.ok||!d.data.some(x=>x.id==='qwen3.8:27b'))process.exit(1);console.log('PRIVATE_MODEL_CATALOG_PASS')}).catch(()=>process.exit(1))"],capture_output=True,text=True)
    need(probe.returncode==0,"model catalog not reachable on private Docker network")
    print(probe.stdout.strip(),flush=True)
    p.post("/ai/accounts/update",{"id":1,"name":"ASA Qwen local","apiKey":"local-llamacpp","rememberApiKey":True,
      "baseURL":NEW,"apiType":"openai-completions","authMode":"","models":[{"recordId":0,"id":MODEL,"name":"Qwen3.8 27B local"}],
      "verifyModel":MODEL,"validateAvailability":False,"syncAgents":True,
      "remark":"Private Docker network, existing llama.cpp; compatibility marker is not a real key. Catalog verified."})
    a=(p.post("/ai/agents/search",{"page":1,"pageSize":20,"info":""}) or {}).get("items") or []
    need(len(a)==1 and a[0]["name"]==NAME and a[0]["baseUrl"]==NEW,"agent account sync mismatch")
    print("NATIVE_AGENT_MODEL_ENDPOINT_PASS",NEW,flush=True)
    need(inspect("asa-llama-llama-1")["State"]["StartedAt"]==start,"llama unexpectedly restarted")
    print("LLAMA_UNCHANGED",flush=True)
if __name__=="__main__":main()
