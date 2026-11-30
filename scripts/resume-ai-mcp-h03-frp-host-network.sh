#!/usr/bin/env bash
# Resume the known incomplete private FRP staging, only when exact old config is present.
set -Eeuo pipefail
[[ $EUID -eq 0 && $(hostname) == admins-MS-7D22 ]] || exit 70
p=/srv/asa-ai-frp-h03
[[ -d "$p" && ! -L "$p" && -f "$p/compose.yaml" && ! -L "$p/compose.yaml" && -f "$p/runtime/frps.toml" && ! -L "$p/runtime/frps.toml" ]] || exit 71
ssh04() { ssh -i /root/.ssh/asa-ai-server_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=yes -o HostKeyAlias=192.168.1.11 asa@100.107.107.119 "$@"; }
[[ $(ssh04 hostname) == asa-ai-server && $(tailscale ip -4) == 100.75.149.26 ]] || exit 72
if [[ $(docker ps --filter name=asa-ai-frp-h03 --format '{{.Names}}') ]] || ss -H -ltn | awk '{print $4}' | grep -Eq ':(7001|39460)$'; then echo EXISTING_RUNNING_OR_PORT_BUSY; exit 73; fi
ssh04 'sudo -n test -f /srv/asa-ai-frp-h04/compose.yaml && test "$(curl -sS -o /dev/null -w "%{http_code}" http://127.0.0.1:39450/mcp)" = 401'
[[ ${1:-} == --apply ]] || { echo PLAN_REPAIR_PRIVATE_H03_FRP_HOST_NETWORK; exit 0; }
umask 077
python3 - <<'PY'
from pathlib import Path
import os, stat
base=Path('/srv/asa-ai-frp-h03')
files=[
(base/'runtime/frps.toml','bindAddr = "0.0.0.0"\nbindPort = 7001\nproxyBindAddr = "0.0.0.0"','bindAddr = "100.75.149.26"\nbindPort = 7001\nproxyBindAddr = "127.0.0.1"'),
(base/'compose.yaml','    ports:\n      - "100.75.149.26:7001:7001/tcp"\n      - "127.0.0.1:39460:39460/tcp"','    network_mode: host')]
for p, old, new in files:
    assert p.read_text().count(old)==1, 'unexpected old config'
    assert not (base/(p.name+'.bridge-original')).exists(), 'existing backup'
for p, old, new in files:
    prev=p.read_text()
    (base/(p.name+'.bridge-original')).write_text(prev)
    st=p.stat()
    tmp=p.with_name(p.name+'.host-candidate')
    with tmp.open('x') as f: f.write(prev.replace(old,new))
    os.chown(tmp, st.st_uid, st.st_gid)
    os.chmod(tmp, stat.S_IMODE(st.st_mode))
    os.replace(tmp,p)
PY
rollback() {
    docker compose -p asa-ai-frp-h03 -f "$p/compose.yaml" stop frps >/dev/null 2>&1 || true
    ssh04 'sudo -n docker compose -p asa-ai-frp-h04 -f /srv/asa-ai-frp-h04/compose.yaml stop frpc' >/dev/null 2>&1 || true
    echo FAILED_NEW_PROJECTS_STOPPED_STATE_RETAINED >&2
}
trap rollback ERR
docker compose -p asa-ai-frp-h03 -f "$p/compose.yaml" config -q
docker compose -p asa-ai-frp-h03 -f "$p/compose.yaml" run --rm --no-deps frps verify -c /run/frp/frps.toml
docker compose -p asa-ai-frp-h03 -f "$p/compose.yaml" up -d --no-build --pull never
ssh04 'sudo -n docker compose -p asa-ai-frp-h04 -f /srv/asa-ai-frp-h04/compose.yaml up -d --no-build --pull never'
for i in $(seq 1 25); do
    if [[ $(curl -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:39460/mcp || true) == 401 ]]; then break; fi
    sleep 1
done
[[ $(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:39460/mcp) == 401 ]]
[[ $(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 -H 'Authorization: Bearer invalid' http://127.0.0.1:39460/mcp) == 401 ]]
curl -fsS --max-time 5 http://127.0.0.1:39460/.well-known/oauth-protected-resource/mcp | python3 -c 'import json,sys; assert json.load(sys.stdin)["resource"]=="https://ai-mcp.asa-lab.ru/mcp"'
curl -fsS --max-time 5 http://127.0.0.1:39460/.well-known/oauth-authorization-server | python3 -c 'import json,sys; assert json.load(sys.stdin)["issuer"].rstrip("/")=="https://ai-mcp.asa-lab.ru"'
ss -H -ltn | awk '{print $4}' | grep -E ':(7001|39460)$' | sort
trap - ERR
echo PRIVATE_FRP_OAUTH_PATH=PASS
docker compose -p asa-ai-frp-h03 -f "$p/compose.yaml" ps
ssh04 'sudo -n docker compose -p asa-ai-frp-h04 -f /srv/asa-ai-frp-h04/compose.yaml ps'
