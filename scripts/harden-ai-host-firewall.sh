#!/usr/bin/env bash
# H04 only. Native UFW rules, visible in the 1Panel host firewall backend.
# No change to Docker daemon, Tailscale policy, router, H03, or school hosts.
set -Eeuo pipefail
export LC_ALL=C
[[ $(hostname) == asa-ai-server ]] || exit 70
[[ $(tailscale ip -4) == 100.107.107.119 ]] || exit 71
ip -4 addr show dev enp3s0 | grep -q '192.168.1.11/24'
systemctl is-active --quiet tailscaled ssh.socket 1panel-core
ufw status | grep -q '^Status: inactive'
rules=$(ufw show added | sed -n '/^ufw /p')
[[ $rules == "ufw allow 19192/tcp" ]] || { echo UNEXPECTED_EXISTING_RULES; exit 72; }
if [[ ${1:-} != --apply ]]; then
    echo 'PLAN: H04 UFW default deny ingress; allow SSH/panel only on LAN 192.168.1.0/24 and tailscale0. Preserve outgoing and Docker; rollback timer before enable.'
    exit 0
fi
[[ $EUID -eq 0 ]] || exit 73
umask 077
backup=/var/lib/asa-ai-host-baseline
install -d -m 0700 "$backup"
[[ ! -e "$backup/ufw-before.tar.gz" ]] || exit 74
tar -C /etc -czf "$backup/ufw-before.tar.gz" ufw default/ufw
# If remote access cannot be re-established, disable only this newly enabled UFW.
# Controller must cancel the timer only after fresh LAN, Tailnet and MCP checks.
systemd-run --unit=asa-ai-ufw-safety-rollback --on-active=180s /usr/sbin/ufw --force disable
ufw default deny incoming
ufw default allow outgoing
for port in 22 19192; do
    ufw allow in on enp3s0 from 192.168.1.0/24 to any port "$port" proto tcp
    ufw allow in on tailscale0 to any port "$port" proto tcp
done
ufw --force delete allow 19192/tcp
ufw --force enable
ufw status verbose
echo UFW_ACTIVE_AWAITING_REMOTE_ACCEPTANCE
