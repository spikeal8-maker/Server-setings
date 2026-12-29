#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
[[ $(hostname) == asa-school-test-01 ]]
base=/opt/asa-test
state=/var/lib/asa-cycle
echo "Plan VM101-only: idle queue, local backup, project runner, MCP, read-only operator dashboard, PR and alerts"
[[ ${1:-} == --apply ]] || exit 0
umask 077
test -f "$base/cycle/worker.py"
test -z "$(docker ps -aq --filter label=ru.asa.cycle)"
test -z "$(docker ps -aq --filter label=ru.asa.vm101.job=v1)"
test -z "$(ss -H -ltn 'sport = :49100')" || systemctl is-active --quiet asa-cycle-dashboard.service
python3 - <<'PY'
import json,pathlib
for f in pathlib.Path('/var/lib/asa-cycle/jobs').glob('*/state.json'):
    x=json.loads(f.read_bytes())
    if not x.get('clean'):raise SystemExit('queue not idle')
PY
backup=$(mktemp -d /root/v101-setup/rollback-suite-XXXXXX)
echo "$backup"
cp -a "$base"/{cycle,definitions.py,mcp.py} "$backup/"
cp -a /etc/systemd/system/asa-cycle* "$backup/"
install -d -m700 /var/cache/asa-cycle/{wheels,deps}
rollback(){
  systemctl disable --now asa-cycle-pr.timer asa-cycle-monitor.timer asa-cycle-dashboard.service || true
  cp -a "$backup"/{mcp.py,definitions.py,cycle} "$base/"
  for file in asa-cycle-dashboard.service asa-cycle-pr.service asa-cycle-pr.timer asa-cycle-monitor.service asa-cycle-monitor.timer asa-cycle.service.d/cache.conf asa-cycle-maintain.service.d/cache.conf; do
    if [[ -f "$backup/$file" ]];then cp -a "$backup/$file" "/etc/systemd/system/$file";else rm -f "/etc/systemd/system/$file";fi
  done
  systemctl daemon-reload
  systemctl restart asa-cycle asa101-mcp
}
trap rollback ERR
systemctl stop asa-cycle.service
for f in api.py worker.py details.py pr_ci.py monitor.py maintain.py browser.js dashboard.py loadtest.py visual.js wheels.py asa-check.py asa-build.sh asa-vitest.sh presets.json;do install -m644 "$f" "$base/cycle/";done
install -m644 definitions.py mcp.py "$base/"
mkdir -p /etc/systemd/system/asa-cycle.service.d
printf '[Service]\nReadWritePaths=/var/cache/asa-cycle\n' >/etc/systemd/system/asa-cycle.service.d/cache.conf
mkdir -p /etc/systemd/system/asa-cycle-maintain.service.d
printf '[Service]\nReadWritePaths=/var/cache/asa-cycle\n' >/etc/systemd/system/asa-cycle-maintain.service.d/cache.conf
for svc in dashboard monitor pr; do
  file=$svc
  [[ $svc != pr ]] || file='pr_ci'
  cat >"/etc/systemd/system/asa-cycle-$svc.service" <<EOF
[Service]
ProtectHome=true
ProtectSystem=strict
NoNewPrivileges=yes
PrivateTmp=true
InaccessiblePaths=-/run/docker.sock -/etc/asa-cycle-git /etc/asa-test /etc/server-settings /var/lib/asa-cycle/agents
MemoryMax=230M
UMask=0077
EOF
  if [[ $svc == dashboard ]];then
    cat >>"/etc/systemd/system/asa-cycle-$svc.service" <<EOF
ExecStart=/usr/bin/python3 -I $base/cycle/dashboard.py
Restart=on-failure
RestrictAddressFamilies=AF_INET AF_UNIX
IPAddressDeny=any
IPAddressAllow=localhost
CapabilityBoundingSet=
[Install]
WantedBy=multi-user.target
EOF
  else
    printf '[Service]\nType=oneshot\nReadWritePaths=/var/lib/asa-cycle\nTimeoutStartSec=155\nExecStart=/usr/bin/python3 -I %s/cycle/%s.py --apply\n' "$base" "$file" >>"/etc/systemd/system/asa-cycle-$svc.service"
    interval=60
    [[ $svc != pr ]] || interval=420
    printf '[Timer]\nOnBootSec=150\nOnUnitInactiveSec=%s\n[Install]\nWantedBy=timers.target\n' "$interval" >"/etc/systemd/system/asa-cycle-$svc.timer"
  fi
done
if ! test -e /etc/asa-cycle-pr.json; then install -m600 pr-policy.json /etc/asa-cycle-pr.json; fi
systemctl daemon-reload
systemctl restart asa-cycle.service asa101-mcp.service
systemctl enable --now asa-cycle-dashboard.service asa-cycle-monitor.timer
systemctl restart asa-cycle-dashboard.service
sleep 3
for unit in asa-cycle.service asa101-mcp.service asa-cycle-dashboard.service; do systemctl is-active "$unit";done
curl -fsS http://127.0.0.1:49100/api -o /dev/null
systemctl start asa-cycle-maintain.service
trap - ERR
echo "PR timer separate. Check dry-run before enabling."
