#!/bin/bash
# Overlay for the existing VM101 lab. Does not touch the runner, FRP or OAuth.
set -euo pipefail
cd "$(dirname "$0")"
[[ $(hostname) == asa-school-test-01 ]]
test -f /etc/server-settings/mcp.env
test -x /opt/server-settings/bin/mcp-1panel-vm101
grep -qx MCP_ACCESS_LEVEL=readonly /etc/server-settings/mcp.env
[[ $(stat -c %a /etc/server-settings/mcp.env) == 600 ]]
printf 'VM101: readonly panel on loopback + 5 lab tools\n'
[[ ${1:-} == --apply ]] || exit 0
test -z "$(docker ps -q --filter label=ru.asa.vm101.job=v1)"
base=/opt/asa-test
backup=/root/v101-setup/pre-panel-overlay
test ! -e "$backup"
install -d -m700 "$backup"
cp -p "$base/mcp.py" "$backup/"
cp -p /etc/systemd/system/asa101-mcp.service "$backup/"
test ! -e /etc/systemd/system/server-settings-1panel-mcp.service.d/vm101.conf
test ! -e /etc/systemd/system/asa101-mcp.service.d/vm101.conf
umask 077
awk -F= '$1=="MCP_AUTH_TOKEN"{print $2}' /etc/server-settings/mcp.env >/etc/asa-test/panel
grep -Eq '^[0-9a-f]{64}$' /etc/asa-test/panel
install -m644 vm101_panel.py "$base/"
install -m644 mcp.py "$base/mcp.py.next"
install -d -m755 /etc/systemd/system/{server-settings-1panel-mcp,asa101-mcp}.service.d
cat >/etc/systemd/system/server-settings-1panel-mcp.service.d/vm101.conf <<'UNIT'
[Service]
ExecStart=
ExecStart=/opt/server-settings/bin/mcp-1panel-vm101 -transport streamable-http -addr http://127.0.0.1:39443/mcp
UNIT
cat >/etc/systemd/system/asa101-mcp.service.d/vm101.conf <<'UNIT'
[Unit]
After=server-settings-1panel-mcp.service
Wants=server-settings-1panel-mcp.service
[Service]
LoadCredential=panel:/etc/asa-test/panel
UNIT
rollback() {
 cp -p "$backup/mcp.py" "$base/mcp.py"
 rm -f /etc/systemd/system/{server-settings-1panel-mcp,asa101-mcp}.service.d/vm101.conf
 systemctl daemon-reload
 systemctl restart server-settings-1panel-mcp asa101-mcp
}
trap rollback ERR
systemctl daemon-reload
systemctl restart server-settings-1panel-mcp
sleep 2
mv "$base/mcp.py.next" "$base/mcp.py"
systemctl restart asa101-mcp
sleep 2
printf '%s\n' '{"jsonrpc":"2.0","method":"tools/list","id":1}' | /usr/local/bin/asa-test-stdio | python3 -c 'import json,sys; tools=json.load(sys.stdin)["result"]["tools"];assert len(tools)==11;print([x["name"] for x in tools])'
printf '%s\n' '{"jsonrpc":"2.0","method":"tools/call","id":2,"params":{"name":"get_system_info","arguments":{}}}' | /usr/local/bin/asa-test-stdio | python3 -c 'import json,sys; assert json.load(sys.stdin)["result"]["structuredContent"]["code"]==200'
trap - ERR
