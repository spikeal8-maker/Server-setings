#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
[[ $(hostname) == asa-school-test-01 ]]
base=/opt/asa-test
state=/var/lib/asa-cycle
echo 'VM101 only: add isolated project queue, preserve existing tools'
[[ ${1:-} == --apply ]] || exit 0
umask 077
python3 -I -c "import requests"
command -v socat >/dev/null
docker compose version
if systemctl is-active --quiet asa-cycle.service; then echo "queue active"; exit 1; fi
rollback(){
    systemctl disable --now asa-cycle.service asa-cycle.socket || true
    if test -f "$state/previous.py";then
        cp -p "$state/previous.py" "$base/mcp.py"
        systemctl restart asa101-mcp
    fi
}
trap rollback ERR
test -e "$base/runner.py"
test -z "$(docker ps -q --filter label=ru.asa.cycle)"
test -z "$(docker ps -q --filter label=ru.asa.vm101.job=v1)"
install -d -m700 "$state" "$state/jobs" "$state/agents"
install -d -m755 "$base/cycle"
if ! test -f "$state/previous.py";then
 cp -p "$base/mcp.py" "$state/previous.py"
fi
python3 - <<'PY'
import json,subprocess,pathlib
images=dict(app='asa-test-browser:1',postgres='postgres:17.7-bookworm',redis='redis:7-alpine',minio='sha256:0afbeab7e413758775d53aad62a08d93773c8288876f8729168665f8d20ef9a3')
ids={k:subprocess.check_output(['docker','image','inspect','-f','{{.Id}}',v],text=True).strip() for k,v in images.items()}
pathlib.Path('/var/lib/asa-cycle/images.json').write_text(json.dumps(ids))
PY
install -m700 agentctl /usr/local/sbin/asa-cycle-agent
install -m644 api.py worker.py details.py browser.js bridge.py asa-check.py asa-build.sh asa-vitest.sh loadtest.py visual.js wheels.py presets.json "$base/cycle/"
install -m644 definitions.py "$base/"
install -m644 mcp.py "$base/mcp.py.next"
cat >/etc/systemd/system/asa-cycle.socket <<'END'
[Socket]
ListenStream=/run/asa-cycle.sock
SocketUser=asa-test
SocketMode=0600
Accept=yes
MaxConnections=10
[Install]
WantedBy=sockets.target
END
cat >/etc/systemd/system/asa-cycle@.service <<'END'
[Service]
ExecStart=/usr/bin/python3 -I /opt/asa-test/cycle/api.py
StandardInput=socket
StandardOutput=socket
StandardError=journal
RuntimeMaxSec=20
MemoryMax=128M
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=true
PrivateNetwork=yes
InaccessiblePaths=-/etc/asa-cycle-git -/run/docker.sock /etc/asa-test /etc/server-settings
ReadWritePaths=/var/lib/asa-cycle
UMask=0077
END
cat >/etc/systemd/system/asa-cycle.service <<'END'
[Unit]
After=docker.service network-online.target
Requires=docker.service
[Service]
ExecStart=/usr/bin/python3 -I /opt/asa-test/cycle/worker.py
MemoryMax=512M
TasksMax=120
NoNewPrivileges=yes
ProtectHome=true
ProtectSystem=strict
PrivateTmp=yes
ReadWritePaths=/var/lib/asa-cycle
InaccessiblePaths=/etc/asa-test /etc/server-settings
UMask=0077
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
END
systemctl daemon-reload
systemctl enable --now asa-cycle.socket asa-cycle.service
systemctl restart asa-cycle.service
mv "$base/mcp.py.next" "$base/mcp.py"

systemctl restart asa101-mcp
sleep 3
for service in asa-cycle.service asa-cycle.socket asa101-mcp.service; do systemctl is-active "$service"; done
printf '%s\n' '{"jsonrpc":"2.0","method":"tools/list","id":1}' '{"jsonrpc":"2.0","method":"tools/call","id":2,"params":{"name":"project_capacity","arguments":{}}}'|/usr/local/bin/asa-test-stdio| python3 -c 'import json,sys;a,b=map(json.loads,sys.stdin);print([x["name"] for x in a["result"]["tools"]],b);assert len(a["result"]["tools"])==28 and not b["result"]["isError"]'
trap - ERR
