#!/usr/bin/env python3
"""Remove only the five completed H04 diagnostic/model-preparation Compose projects.
Preserve running services, model weights, output, images, compose files and evidence.
Use the native 1Panel Compose delete operation with withFile=false and force=false.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import datetime

PROJECTS={
    "asa-flux-encoder":["asa-flux-encoder-convert-1"],
    "asa-flux-download":["asa-flux-download-download-1"],
    "asa-llama-check":["asa-llama-check-help-1"],
    "asa-ai-models":["asa-ai-models-model-download-1"],
    "asa-gpu-check":["asa-gpu-check-gpu3090-1","asa-gpu-check-gpu3060-1"],
}
KEEP={"asa-comfyui","asa-llama","asa-ai-frp-h04"}
def require(ok,msg):
    if not ok: raise RuntimeError(msg)
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    require(socket.gethostname()=="asa-ai-server" and os.geteuid()==0,"wrong host")
    spec=importlib.util.spec_from_file_location("panel","/srv/asa-ai/config/ai-server-1panel-compose.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);panel=m.Panel()
    inventory={x["name"]:x for x in panel.inventory()}
    require(KEEP.issubset(inventory),"missing runtime project")
    require(all(any(c["state"]=="running" for c in inventory[n]["containers"]) for n in KEEP),"runtime not running")
    approved=[]
    for name,containers in PROJECTS.items():
        row=inventory.get(name)
        if row is None:continue
        path=Path("/opt/1panel/docker/compose")/name/"docker-compose.yml"
        require(row["createdBy"]=="1Panel" and row["path"]==str(path) and path.is_file() and not path.is_symlink(),"unexpected compose ownership")
        require(sorted(c["name"] for c in row["containers"])==sorted(containers),"unexpected project containers")
        for c in containers:
            info=json.loads(subprocess.check_output(["docker","inspect",c]))[0]
            require(info["State"]["Status"]=="exited" and info["State"]["ExitCode"]==0 and info["Config"]["Labels"].get("com.docker.compose.project")==name,"job not completed")
            require(all(x["Type"]=="bind" for x in info.get("Mounts",[])),"unexpected volume; refuse cleanup")
        approved.append((name,path,containers))
    print("CLEANUP_PLAN",json.dumps([{"name":n,"containers":c} for n,p,c in approved]),flush=True)
    if not args.apply:return
    os.umask(0o077)
    evidence=Path("/var/lib/asa-ai-host-baseline/completed-jobs")
    evidence.mkdir(mode=0o700,parents=True,exist_ok=True)
    require(not evidence.is_symlink(),"unsafe evidence directory")
    for n,p,containers in approved:
        for c in containers:
            log=subprocess.check_output(["docker","logs","--tail","120",c],stderr=subprocess.STDOUT)
            (evidence/(c+".log")).write_bytes(log)
        (evidence/(n+".compose.yaml")).write_bytes(p.read_bytes())
        panel.post("/containers/compose/operate",{"name":n,"operation":"delete","path":str(p),"withFile":False,"force":False})
        print("REMOVED_COMPLETED_PROJECT",n,flush=True)
    now={x["name"]:x for x in panel.inventory()}
    require(not any(n in now for n,p,c in approved),"completed projects still present")
    require(KEEP.issubset(now),"runtime missing")
    print("RUNTIME_PROJECTS_PRESERVED",sorted(KEEP),flush=True)
if __name__=="__main__":main()
