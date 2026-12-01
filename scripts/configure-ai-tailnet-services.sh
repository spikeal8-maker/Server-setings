#!/usr/bin/env bash
# Private Tailscale TCP forwarding to loopback-only 1Panel Compose ports.
# Does not enable Funnel, edit ACLs, router NAT, Docker or existing proxies.
set -Eeuo pipefail
[[ $(hostname) == asa-ai-server ]] || exit 70
[[ $(tailscale ip -4) == 100.107.107.119 ]] || exit 71
case "${1:-}" in
  llama) port=8080; health=http://127.0.0.1:8080/health ;;
  comfy) port=8188; health=http://127.0.0.1:8188/system_stats ;;
  *) exit 2 ;;
esac
curl -fsS --max-time 10 "$health" >/dev/null
tailscale serve status --json | python3 -c 'import json,sys; p=str(sys.argv[1]); d=json.load(sys.stdin) or {}; a=(d.get("TCP") or {}).get(p); assert not any((d.get("AllowFunnel") or {}).values()), "existing Funnel config requires review"; assert a is None or a.get("TCPForward")==f"127.0.0.1:{p}", "existing conflicting port"' "$port"
if [[ ${2:-} != --apply ]]; then
    echo "PLAN private Tailnet TCP $port -> 127.0.0.1:$port"
    exit 0
fi
[[ $EUID -eq 0 ]] || exit 73
tailscale serve --bg --tcp="$port" "tcp://127.0.0.1:$port"
tailscale serve status
