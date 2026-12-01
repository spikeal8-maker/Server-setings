#!/usr/bin/env python3
"""Native 1Panel Compose workflow on H04. No public admin/API listeners.
Only the named AI projects are accepted; actual execution is by 1Panel.
The existing local panel credential remains on H04 and never enters output.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import time
import urllib.request
import urllib.error
import uuid
import subprocess

ROOT=Path("/srv/asa-ai")
CONFIG=ROOT/"config"
HOST="asa-ai-server"
NAMES={"asa-gpu-check","asa-ai-models","asa-llama","asa-comfyui","asa-llama-check"}
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class Panel:
    def __init__(self):
        p=Path("/etc/server-settings/mcp.env")
        st=p.lstat()
        if p.is_symlink() or st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=0o600:
            raise RuntimeError("untrusted panel credential configuration")
        vals=dict(line.split("=",1) for line in p.read_text().splitlines() if "=" in line and not line.startswith("#"))
        self.key=vals["PANEL_ACCESS_TOKEN"]
        if not re.fullmatch(r"[a-fA-F0-9]{32}",self.key) or vals.get("PANEL_HOST")!="http://127.0.0.1:19192":
            raise RuntimeError("invalid local panel configuration")
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def post(self,path,body):
        stamp=str(int(time.time()))
        req=urllib.request.Request("http://127.0.0.1:19192/api/v2"+path,
            data=json.dumps(body).encode(),method="POST",
            headers={"Content-Type":"application/json","1Panel-Timestamp":stamp,
                     "1Panel-Token":hashlib.md5(("1panel"+self.key+stamp).encode()).hexdigest()})
        try:
            with self.opener.open(req,timeout=60) as r:
                res=json.load(r)
        except Exception as e:
            raise RuntimeError("panel request failed: "+path+" "+type(e).__name__) from None
        if res.get("code") not in (0,200):
            # The response is not logged because it can contain environment data.
            raise RuntimeError("panel returned error: "+path+" code="+str(res.get("code")))
        return res.get("data")
    def inventory(self):
        data=self.post("/containers/compose/search",{"page":1,"pageSize":100,"name":"","orderBy":"created_at","order":"null"}) or {}
        rows=data.get("items") or []
        if int(data.get("total",0))>len(rows): raise RuntimeError("compose inventory incomplete")
        return [{"name":r.get("name"),"path":r.get("path"),"createdBy":r.get("createdBy"),"status":r.get("status"),"containers":[{"name":c.get("name"),"state":c.get("state")} for c in (r.get("containers") or [])]} for r in rows]
    def create(self,name,compose,apply):
        if name not in NAMES or not compose.startswith("name: "+name+"\n"):
            raise RuntimeError("unexpected project identity")
        if any(x["name"]==name for x in self.inventory()):
            print("PROJECT_ALREADY_PRESENT",name,flush=True)
            return
        req={"taskID":str(uuid.uuid4()),"name":name,"dirName":name,
             "from":"edit","file":compose,"path":"","template":0,"env":"","forcePull":False}
        valid=self.post("/containers/compose/test",req)
        if valid is not True:
            raise RuntimeError("1Panel compose syntax check not confirmed "+name)
        print("PANEL_COMPOSE_TEST_PASS",name,flush=True)
        if apply:
            self.post("/containers/compose",req)
            print("PANEL_COMPOSE_SUBMITTED",name,req["taskID"],flush=True)

def gpu_probe(profile):
    p=profile
    rows=["name: asa-gpu-check","services:"]
    for label,record in (("gpu3090",p["llama"]),("gpu3060",p["comfyui"])):
        rows += [f"  {label}:",f"    image: {p['probe_image']}","    platform: linux/amd64",
            '    restart: "no"','    devices:',f'      - "nvidia.com/gpu={record["gpu_uuid"]}"',
            '    command: ["nvidia-smi", "--query-gpu=name,uuid,memory.total,driver_version", "--format=csv,noheader"]',
            '    network_mode: none','    cap_drop: [ALL]','    security_opt: ["no-new-privileges:true"]']
    return "\n".join(rows)+"\n"

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=["status","prep","llama","comfy","llama-check","build-comfy","activate-comfy"])
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    if socket.gethostname()!=HOST or os.geteuid()!=0: raise RuntimeError("wrong host")
    panel=Panel()
    if args.stage=="status":
        print(json.dumps(panel.inventory(),ensure_ascii=False));return
    profile=json.loads((CONFIG/"ai-server-1panel.json").read_text())
    assert profile["host"]==HOST
    if args.stage=="prep":
        panel.create("asa-gpu-check",gpu_probe(profile),args.apply)
        panel.create("asa-ai-models",(CONFIG/"models.compose.yaml").read_text(),args.apply)
    elif args.stage=="build-comfy":
        tag="asa-comfyui:0.46.0-cu128-a277b5b"
        tid=str(uuid.uuid4())
        if args.apply:
            panel.post("/containers/image/build",{"taskID":tid,"from":"path","name":tag,"dockerfile":"/srv/asa-ai/build/comfyui/Dockerfile","tags":[],"args":[]})
            print("PANEL_IMAGE_BUILD_SUBMITTED",tag,tid,flush=True)
    elif args.stage=="activate-comfy":
        path="/opt/1panel/docker/compose/asa-comfyui/docker-compose.yml"
        rows=[x for x in panel.inventory() if x["name"]=="asa-comfyui" and x["path"]==path and x["createdBy"]=="1Panel"]
        if len(rows)!=1: raise RuntimeError("expected native ComfyUI record not found")
        cfg=(CONFIG/"comfyui.compose.yaml").read_text()
        tid=str(uuid.uuid4())
        if args.apply:
            panel.post("/containers/compose/update",{"taskID":tid,"name":"asa-comfyui","path":path,"detailPath":path,"content":cfg,"env":"","forcePull":False})
            print("PANEL_COMFY_UPDATE_SUBMITTED",tid,flush=True)
    elif args.stage=="llama-check":
        image=profile["llama"]["image"]
        cfg=f"""name: asa-llama-check\nservices:\n  help:\n    image: {image}\n    platform: linux/amd64\n    command: ["--help"]\n    restart: "no"\n    network_mode: none\n    cap_drop: [ALL]\n    security_opt: ["no-new-privileges:true"]\n"""
        panel.create("asa-llama-check",cfg,args.apply)
    elif args.stage=="llama":
        cfg=(CONFIG/"llama.compose.yaml").read_text()
        panel.create("asa-llama",cfg,args.apply)
    else:
        cfg=(CONFIG/"comfyui.compose.yaml").read_text()
        panel.create("asa-comfyui",cfg,args.apply)
if __name__=="__main__":
    main()
