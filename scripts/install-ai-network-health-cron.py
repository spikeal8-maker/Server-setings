#!/usr/bin/env python3
"""Native H04 1Panel read-only network health cron. Plan by default."""
import argparse
import importlib.util
import os
import socket
import subprocess

NAME = "ASA-AI-network-health-5m"
CHECK = r'''#!/usr/bin/env bash
set -u
test "$(hostname)" = asa-ai-server || exit 70
bad=0
printf 'ASA_AI_NETWORK_HEALTH %s\n' "$(date -Is)"
if ip -4 route show default | grep -q '^default '; then echo GATEWAY_OK; else echo GATEWAY_FAIL; bad=1; fi
for d in github.com login.tailscale.com ai-mcp.asa-lab.ru; do
    if timeout 5 getent ahostsv4 "$d" >/dev/null; then echo "DNS_OK $d"; else echo "DNS_FAIL $d"; bad=1; fi
done
if timeout 5 tailscale status --json | python3 -c 'import json,sys; j=json.load(sys.stdin); assert j.get("BackendState")=="Running" and j.get("Self",{}).get("Online")'; then echo TAILNET_OK; else echo TAILNET_FAIL; bad=1; fi
if ss -tnpH | grep frpc | grep -q ESTAB; then echo FRP_TCP_ESTABLISHED; else echo FRP_TCP_NOT_ESTABLISHED; bad=1; fi
http_check() {
    local url="$1" expected="$2" got
    got="$(curl --max-time 5 -s -o /dev/null -w '%{http_code}' "$url" || true)"
    if [ "$got" = "$expected" ]; then echo "HTTP_OK $url $got"; else echo "HTTP_FAIL $url expected=$expected got=$got"; bad=1; fi
}
http_check http://127.0.0.1:8080/health 200
http_check http://127.0.0.1:8188/system_stats 200
http_check http://127.0.0.1:39450/mcp 401
http_check https://ai-mcp.asa-lab.ru/mcp 401
if [ "$bad" -eq 0 ]; then echo ASA_AI_NETWORK_CURRENT_PATH_PASS; else echo ASA_AI_NETWORK_CURRENT_PATH_FAIL; fi
echo INDEPENDENT_FRP_FAILOVER_NOT_ACCEPTED
exit "$bad"
'''
def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)

def jobs(panel):
    data = panel.post("/cronjobs/search", {"page":1,"pageSize":100,"info":"","orderBy":"createdAt","order":"descending","groupIDs":[]}) or {}
    rows = data.get("items") or []
    need(data.get("total")==len(rows), "incomplete native cron list")
    return rows

def install(panel, apply):
    payload = {"name":NAME,"type":"shell","specCustom":True,"spec":"*/5 * * * *","executor":"bash","scriptMode":"input","script":CHECK,"user":"","retainCopies":288,"retryTimes":0,"timeout":60,"ignoreErr":False,"groupID":0,"containerName":"","command":"","secret":"","args":""}
    rows = [r for r in jobs(panel) if r.get("name")==NAME]
    need(len(rows)<=1, "duplicate health job")
    if not rows:
        print("PLAN_CREATE", NAME)
        if not apply:
            return
        panel.post("/cronjobs",payload)
        rows=[r for r in jobs(panel) if r.get("name")==NAME]
    need(len(rows)==1, "native health cron not found")
    row=rows[0]
    need(all(row.get(k)==v for k,v in payload.items() if k not in ("containerName","command","secret","args")), "native health job drift")
    need(row.get("status")=="Enable", "native cron is not enabled")
    print("NATIVE_HEALTH_CRON_PASS",row["id"],row["spec"],row["status"])

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    need(socket.gethostname()=="asa-ai-server" and os.geteuid()==0,"wrong host or user")
    subprocess.run(["bash","-n"],input=CHECK,text=True,check=True)
    spec=importlib.util.spec_from_file_location("panel","/srv/asa-ai/config/ai-server-1panel-compose.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    install(m.Panel(),args.apply)

if __name__=="__main__":
    main()
