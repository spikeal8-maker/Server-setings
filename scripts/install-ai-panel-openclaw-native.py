#!/usr/bin/env python3
"""Native H04 OpenClaw staging. Reuse existing private llama.cpp, no new model.
No public listener, no channel credentials, no GPU devices, no Docker socket.
"""
import argparse, importlib.util, json, os, socket, subprocess, urllib.request, uuid
NAME = "asa-openclaw"
ACCOUNT = "ASA Qwen local"
MODEL = "qwen3.8:27b"
BASE = "http://100.107.107.119:8080/v1"
VERSION = "2026.11.12"
PORT = 18789

def need(ok,msg):
    if not ok: raise RuntimeError(msg)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    need(socket.gethostname()=="asa-ai-server" and os.geteuid()==0,"wrong host")
    spec=importlib.util.spec_from_file_location("panel","/srv/asa-ai/config/ai-server-1panel-compose.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m); p=m.Panel()
    with urllib.request.urlopen(BASE+"/models",timeout=8) as r:
        need(any(x["id"]==MODEL for x in json.load(r)["data"]),"wrong local model")
    need(not any(x["name"]==NAME for x in p.inventory()),"agent compose already exists")
    need((p.post("/ai/agents/search",{"page":1,"pageSize":20,"info":""}) or {}).get("total",0)==0,"existing agent; do not overwrite")
    with socket.socket() as sock: need(sock.connect_ex(("127.0.0.1",PORT))!=0,"agent port occupied")
    def accounts():
        data=p.post("/ai/accounts/search",{"page":1,"pageSize":100,"provider":"custom","name":ACCOUNT}) or {}
        need(int(data.get("total",0))<=100,"account inventory incomplete")
        return [x for x in data.get("items") or [] if x.get("name")==ACCOUNT]
    existing=accounts()
    need(len(existing)<=1,"duplicate account")
    if existing:
        row=existing[0]
        need(row.get("baseUrl")==BASE and row.get("apiType")=="openai-completions" and any(x.get("id")==MODEL for x in row.get("models") or []),"existing account differs")
    print("PLAN_NATIVE_OPENCLAW",VERSION,"loopback",PORT,"cpu",2,"RAM GiB",3,"model",MODEL,flush=True)
    if not args.apply:return
    if not existing:
        # 1Panel v2.5.1 requires a nonempty field. This non-secret compatibility
        # marker is not a real authentication key; existing Tailnet model has none.
        p.post("/ai/accounts",{"provider":"custom","name":ACCOUNT,"apiKey":"local-llamacpp","rememberApiKey":True,
            "baseURL":BASE,"apiType":"openai-completions","authMode":"","models":[{"recordId":0,"id":MODEL,"name":"Qwen3.8 27B local"}],
            "verifyModel":MODEL,"validateAvailability":False,
            "remark":"Private existing llama.cpp; API key field is compatibility marker only. No paid fallback. Catalog verified; inference not tested here."})
        existing=accounts()
        need(len(existing)==1,"account readback failed")
    account=existing[0]["id"]
    task=str(uuid.uuid4())
    result=p.post("/ai/agents",{"name":NAME,"remark":"Private personal assistant, uses existing Qwen. No public exposure or channel credentials.",
        "appVersion":VERSION,"webUIPort":PORT,"allowedOrigins":["http://127.0.0.1:18789","http://localhost:18789"],
        "agentType":"openclaw","model":MODEL,"accountId":account,"taskID":task,
        "advanced":True,"containerName":"asa-openclaw","allowPort":False,"specifyIP":"127.0.0.1",
        "restartPolicy":"unless-stopped","cpuQuota":2,"memoryLimit":3,"memoryUnit":"G",
        "pullImage":True,"editCompose":False,"dockerCompose":""})
    print("NATIVE_AGENT_SUBMITTED",task,"agent_id",result.get("id") if isinstance(result,dict) else None,"account_id",account,flush=True)
if __name__=="__main__":main()
