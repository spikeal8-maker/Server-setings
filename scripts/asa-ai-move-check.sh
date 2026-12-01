#!/usr/bin/env bash
# H04 read-only commissioning diagnostics. No network or service mutations.
set -u
export LC_ALL=C
[[ $(hostname) == asa-ai-server ]] || { echo "STOP: wrong host"; exit 70; }
[[ $EUID -eq 0 ]] || { echo "Run locally: sudo /usr/local/sbin/asa-ai-move-check"; exit 77; }
bad=0
warn=0
ok(){ printf 'PASS %s\n' "$*"; }
fail(){ printf 'FAIL %s\n' "$*"; bad=1; }
warning(){ printf 'WARN %s\n' "$*"; warn=1; }
echo "ASA AI Server — network and boot acceptance"
date -Is
echo "=== LOCAL NETWORK (DHCP) ==="
ip -br -4 addr show scope global
ip -4 route show default
if ip -4 route show default | grep -q '^default '; then ok DEFAULT_ROUTE; else fail NO_DEFAULT_ROUTE; fi
if ip -4 addr show dev enp3s0 scope global | grep -q 'inet '; then ok ETHERNET_IPV4; else warning ETHERNET_NO_IPV4; fi
resolvectl dns || warning DNS_STATUS_UNAVAILABLE
echo "=== SERVICES ==="
for unit in docker containerd ssh.socket tailscaled 1panel-core 1panel-agent systemd-networkd systemd-resolved asa-ai-mcp-oauth-gateway server-settings-1panel-mcp; do
 if systemctl is-active --quiet "$unit" && systemctl is-enabled --quiet "$unit"; then ok "$unit"; else fail "$unit not active/enabled"; fi
done
systemctl --failed --no-pager
echo "=== DOCKER ==="
docker ps --format '{{.Names}} {{.Status}}'
for c in asa-llama-llama-1 asa-comfyui-comfyui-1 asa-openclaw asa-ai-frp-h04-frpc-1; do
 if [[ $(docker inspect -f '{{.State.Running}} {{.HostConfig.RestartPolicy.Name}}' "$c" 2>/dev/null) == "true unless-stopped" ]]; then ok "$c running restart-policy"; else fail "$c"; fi
done
echo "=== APPLICATIONS ==="
http_check() {
 local name="$1" url="$2" expected="$3" actual
 actual="$(curl --noproxy '*' -s --max-time 6 -o /dev/null -w '%{http_code}' "$url" || true)"
 if [[ $actual == "$expected" ]]; then ok "$name HTTP $actual"; else fail "$name expected=$expected actual=$actual"; fi
}
http_check LLAMA http://127.0.0.1:8080/health 200
http_check COMFY http://127.0.0.1:8188/system_stats 200
http_check OPENCLAW http://127.0.0.1:18789/healthz 200
http_check MCP_LOCAL_AUTH http://127.0.0.1:39450/mcp 401
echo "=== REMOTE CONNECTIVITY ==="
for d in github.com login.tailscale.com ai-mcp.asa-lab.ru; do
 if timeout 6 getent ahostsv4 "$d" >/dev/null; then ok "DNS $d"; else fail "DNS $d"; fi
done
if timeout 6 tailscale status --json | python3 -c 'import json,sys; j=json.load(sys.stdin); assert j.get("BackendState")=="Running" and j.get("Self",{}).get("Online")'; then ok TAILNET_LOCAL_STATUS; else fail TAILNET_LOCAL_STATUS; fi
if timeout 10 tailscale ping --c=1 --timeout=6s asa-test-ubuntu; then ok H03_TAILNET_PEER; else fail H03_TAILNET_PEER; fi
if ss -tnpH | grep frpc | grep -q ESTAB; then ok FRPC_ESTABLISHED; else fail FRPC_NOT_ESTABLISHED; fi
http_check MCP_PUBLIC_AUTH https://ai-mcp.asa-lab.ru/mcp 401
echo "=== RECOVERY BOUNDARIES ==="
echo "Existing FRP depends on Tailscale; independent dual-FRP failover is not accepted."
echo "Do not replace destination-network DNS or assign a static school address without approval."
echo "Local 1Panel: http://127.0.0.1:19192 (owner-protected login)."
echo "If Ethernet has no DHCP lease, check physical link and school IT authorization."
echo "No configuration changes made."
if [[ $bad -ne 0 ]]; then echo "RESULT CURRENT_PATH_FAIL"; exit 1; fi
if [[ $warn -ne 0 ]]; then echo "RESULT CURRENT_PATH_PASS_WITH_WARNINGS"; else echo "RESULT CURRENT_PATH_PASS"; fi
