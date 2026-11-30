#!/usr/bin/env bash
# H04 NVIDIA host prerequisites. Invoked from the existing authorized 1Panel
# administration path. AI applications are created by 1Panel Compose, not here.
set -Eeuo pipefail
export LC_ALL=C
[[ $(hostname) == asa-ai-server ]] || { echo WRONG_HOST; exit 70; }
kernel=$(uname -r)
[[ $kernel == 6.8.0-151-generic ]] || { echo KERNEL_CHANGED_REVIEW_REQUIRED; exit 71; }
lspci -nn | grep -q '10de:2204'
lspci -nn | grep -q '10de:2487'
packages=(linux-modules-nvidia-580-server-open-"$kernel" linux-modules-nvidia-580-server-open-generic nvidia-driver-580-server-open)
echo "NVIDIA_DRIVER_PLAN kernel=$kernel secure_boot=$(mokutil --sb-state | head -1)"
plan=$(apt-get -s --no-install-recommends --no-remove install "${packages[@]}")
printf '%s\n' "$plan" | grep -E 'upgraded,|^Inst (nvidia-|linux-modules-nvidia-)'
if printf '%s\n' "$plan" | grep -Eq '^Remv |^Inst (nvidia-dkms|linux-image-)'; then
    echo UNEXPECTED_REMOVAL_DKMS_OR_KERNEL; exit 72
fi
if [[ ${1:-} != --apply ]]; then
    echo PLAN_ONLY; exit 0
fi
[[ $EUID -eq 0 ]] || exit 73
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
apt-get -y --no-install-recommends --no-remove install "${packages[@]}"
printf 'SIGNER='; modinfo -k "$kernel" -F signer nvidia
test -n "$(modinfo -k "$kernel" -F signer nvidia)"
# Signed-by restriction; download only from the official NVIDIA repository.
key=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
list=/etc/apt/sources.list.d/nvidia-container-toolkit.list
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
curl -fsSL --retry 2 --max-time 60 https://nvidia.github.io/libnvidia-container/gpgkey -o "$tmp/gpgkey"
fingerprint=$(gpg --batch --show-keys --with-colons "$tmp/gpgkey" | awk -F: '$1=="fpr"{print $10;exit}')
[[ "$fingerprint" == C95B321B61E88C1809C4F759DDCAE044F796ECB0 ]] || { echo NVIDIA_REPO_KEY_UNEXPECTED; exit 74; }
gpg --batch --dearmor -o "$tmp/nvidia.gpg" "$tmp/gpgkey"
printf '%s\n' 'deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://nvidia.github.io/libnvidia-container/stable/deb/amd64 /' > "$tmp/nvidia.list"
for x in "$key" "$list"; do
    [[ ! -L "$x" ]] || exit 75
done
if [[ -f $key ]]; then cmp -s "$tmp/nvidia.gpg" "$key" || { echo EXISTING_KEY_DIFFERENT; exit 76; }
else install -m 0644 "$tmp/nvidia.gpg" "$key"; fi
if [[ -f $list ]]; then cmp -s "$tmp/nvidia.list" "$list" || { echo EXISTING_LIST_DIFFERENT; exit 77; }
else install -m 0644 "$tmp/nvidia.list" "$list"; fi
apt-get update -o Acquire::Retries=2
apt-get -y --no-install-recommends --no-remove install nvidia-container-toolkit
backup=/var/lib/asa-ai-host-baseline
install -d -m 0700 "$backup"
if [[ -f /etc/docker/daemon.json ]]; then
    [[ ! -L /etc/docker/daemon.json ]] || exit 78
    if [[ ! -f $backup/docker-daemon.json.before-nvidia ]]; then
        install -m 0600 /etc/docker/daemon.json "$backup/docker-daemon.json.before-nvidia"
    fi
    cp /etc/docker/daemon.json "$tmp/daemon.json"
else printf '{}\n' > "$tmp/daemon.json"; fi
nvidia-ctk runtime configure --runtime=docker --config="$tmp/daemon.json"
dockerd --validate --config-file="$tmp/daemon.json"
install -d -m 0755 /etc/docker
install -m 0644 "$tmp/daemon.json" /etc/docker/daemon.json
dpkg-query -W -f='${Package} ${Version}\n' nvidia-driver-580-server-open nvidia-utils-580-server nvidia-container-toolkit
systemctl is-active tailscaled docker 1panel-core 1panel-agent server-settings-1panel-mcp asa-ai-mcp-oauth-gateway
echo NVIDIA_HOST_PACKAGES_STAGED_REBOOT_AND_GPU_VALIDATION_REQUIRED
