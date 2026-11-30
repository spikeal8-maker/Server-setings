#!/usr/bin/env bash
# Dedicated private H04 -> H03 FRP transport. No public DNS, firewall or existing service changes.
set -Eeuo pipefail
H03=admins-MS-7D22
H04=asa-ai-server
H03_IP=100.75.149.26
H04_IP=100.107.107.119
H03_DIR=/srv/asa-ai-frp-h03
H04_DIR=/srv/asa-ai-frp-h04
FRPS_IMAGE=ghcr.io/fatedier/frps@sha256:48720c81f048e842f7f0b8053753c1a8514053d59d2dee8a953f67995de73a18
FRPC_IMAGE=ghcr.io/fatedier/frpc@sha256:7a0a18bc9c83dc106a7e5213a890f521affdf90d595829c56b0ed8481377d50e
IDENTITY=/root/.ssh/asa-ai-server_ed25519
[[ $# -le 1 ]] || exit 2
if [[ ${1:-} != --apply ]]; then
    [[ $# -eq 0 ]] || exit 2
    printf '%s\n' 'PLAN: H03 Tailscale:7001 -> dedicated FRPS -> 127.0.0.1:39460; H04 FRPC -> OAuth 127.0.0.1:39450. mTLS + unique token. No DNS/HTTPS/WAN changes.'
    exit 0
fi
[[ $EUID -eq 0 && $(hostname) == "$H03" ]] || { echo WRONG_H03; exit 70; }
umask 077
ssh04() {
    ssh -i "$IDENTITY" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=yes -o HostKeyAlias=192.168.1.11 "asa@$H04_IP" "$@"
}
[[ $(ssh04 hostname) == "$H04" ]] || { echo WRONG_H04; exit 71; }
[[ $(tailscale ip -4) == "$H03_IP" && $(ssh04 'tailscale ip -4') == "$H04_IP" ]] || exit 72
[[ ! -e "$H03_DIR" && ! -L "$H03_DIR" ]] || { echo EXISTING_H03_STATE; exit 73; }
ssh04 'sudo -n test ! -e /srv/asa-ai-frp-h04 && sudo -n test ! -L /srv/asa-ai-frp-h04 && test "$(curl -sS -o /dev/null -w "%{http_code}" --max-time 5 http://127.0.0.1:39450/mcp)" = 401' || { echo H04_PREFLIGHT_FAILED; exit 74; }
if ss -H -ltn | awk '{print $4}' | grep -Eq ':(7001|39460)$'; then echo PORT_IN_USE; exit 75; fi
if docker compose ls --all --format json | grep -q '"asa-ai-frp-h03"'; then echo PROJECT_EXISTS; exit 76; fi
ssh04 'sudo -n docker compose ls --all --format json' | { if grep -q '"asa-ai-frp-h04"'; then exit 77; fi; }
docker image inspect "$FRPS_IMAGE" >/dev/null
ssh04 "sudo -n docker pull '$FRPC_IMAGE'"
install -d -m 0700 "$H03_DIR" "$H03_DIR/ca" "$H03_DIR/runtime"
ssh04 'test "$(hostname)" = asa-ai-server && sudo -n install -d -m 0700 /srv/asa-ai-frp-h04 /srv/asa-ai-frp-h04/runtime'
rollback() {
    docker compose -p asa-ai-frp-h03 -f "$H03_DIR/compose.yaml" stop frps >/dev/null 2>&1 || true
    ssh04 'sudo -n docker compose -p asa-ai-frp-h04 -f /srv/asa-ai-frp-h04/compose.yaml stop frpc' >/dev/null 2>&1 || true
    echo FAILED_NEW_PROJECTS_STOPPED_STATE_RETAINED >&2
}
trap rollback ERR
openssl req -x509 -newkey rsa:3072 -nodes -days 730 -sha256 -subj /CN=ASA-AI-FRP-CA -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' -addext 'keyUsage=critical,keyCertSign,cRLSign' -keyout "$H03_DIR/ca/ca.key" -out "$H03_DIR/runtime/ca.crt" >/dev/null 2>&1
openssl req -new -newkey rsa:3072 -nodes -subj /CN=asa-ai-frp-h03 -keyout "$H03_DIR/runtime/server.key" -out "$H03_DIR/ca/server.csr" >/dev/null 2>&1
printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature,keyEncipherment' 'extendedKeyUsage=serverAuth' 'subjectAltName=DNS:asa-ai-frp-h03,IP:100.75.149.26' > "$H03_DIR/ca/server.ext"
openssl x509 -req -in "$H03_DIR/ca/server.csr" -CA "$H03_DIR/runtime/ca.crt" -CAkey "$H03_DIR/ca/ca.key" -CAcreateserial -days 365 -sha256 -extfile "$H03_DIR/ca/server.ext" -out "$H03_DIR/runtime/server.crt" >/dev/null 2>&1
# The H04 private key is generated on H04 and never leaves it.
ssh04 'sudo -n sh -c "umask 077; openssl req -new -newkey rsa:3072 -nodes -subj /CN=asa-ai-server-frpc -keyout /srv/asa-ai-frp-h04/runtime/client.key -out /srv/asa-ai-frp-h04/client.csr >/dev/null 2>&1; cat /srv/asa-ai-frp-h04/client.csr"' > "$H03_DIR/ca/client.csr"
printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature' 'extendedKeyUsage=clientAuth' > "$H03_DIR/ca/client.ext"
openssl x509 -req -in "$H03_DIR/ca/client.csr" -CA "$H03_DIR/runtime/ca.crt" -CAkey "$H03_DIR/ca/ca.key" -CAcreateserial -days 365 -sha256 -extfile "$H03_DIR/ca/client.ext" -out "$H03_DIR/runtime/client.crt" >/dev/null 2>&1
openssl rand -hex 32 > "$H03_DIR/runtime/auth.token"
# New route material moves only inside the already verified encrypted SSH connection.
tar -C "$H03_DIR/runtime" -cf - ca.crt client.crt auth.token | ssh04 'sudo -n tar -xf - -C /srv/asa-ai-frp-h04/runtime --no-same-owner --no-same-permissions'
rm "$H03_DIR/runtime/client.crt"
cat > "$H03_DIR/runtime/frps.toml" <<'EOF'
bindAddr = "0.0.0.0"
bindPort = 7001
proxyBindAddr = "0.0.0.0"
allowPorts = [{ single = 39460 }]
auth.method = "token"
auth.tokenSource.type = "file"
auth.tokenSource.file.path = "/run/frp/auth.token"
auth.additionalScopes = ["HeartBeats", "NewWorkConns"]
transport.tls.force = true
transport.tls.certFile = "/run/frp/server.crt"
transport.tls.keyFile = "/run/frp/server.key"
transport.tls.trustedCaFile = "/run/frp/ca.crt"
log.to = "console"
log.level = "info"
EOF
cat > "$H03_DIR/compose.yaml" <<EOF
services:
  frps:
    image: $FRPS_IMAGE
    command: ["-c", "/run/frp/frps.toml"]
    user: "65532:65532"
    restart: unless-stopped
    read_only: true
    cap_drop: ["ALL"]
    security_opt: ["no-new-privileges:true"]
    pids_limit: 64
    mem_limit: 128m
    ports:
      - "100.75.149.26:7001:7001/tcp"
      - "127.0.0.1:39460:39460/tcp"
    volumes:
      - "$H03_DIR/runtime:/run/frp:ro"
    logging:
      driver: json-file
      options: {max-size: "5m", max-file: "3"}
EOF
# Bind-mounted runtime is readable only by the dedicated non-root numeric UID.
chown 65532:65532 "$H03_DIR/runtime" "$H03_DIR/runtime/"*
chmod 0700 "$H03_DIR/runtime"
chmod 0600 "$H03_DIR/runtime/"*
ssh04 'sudo -n bash -s' <<'H04_SETUP'
set -Eeuo pipefail
test "$(hostname)" = asa-ai-server
umask 077
p=/srv/asa-ai-frp-h04
cat > "$p/runtime/frpc.toml" <<'EOF'
serverAddr = "100.75.149.26"
serverPort = 7001
loginFailExit = false
auth.method = "token"
auth.tokenSource.type = "file"
auth.tokenSource.file.path = "/run/frp/auth.token"
auth.additionalScopes = ["HeartBeats", "NewWorkConns"]
transport.tls.enable = true
transport.tls.certFile = "/run/frp/client.crt"
transport.tls.keyFile = "/run/frp/client.key"
transport.tls.trustedCaFile = "/run/frp/ca.crt"
transport.tls.serverName = "asa-ai-frp-h03"
log.to = "console"
log.level = "info"
[[proxies]]
name = "asa-ai-oauth-gateway"
type = "tcp"
localIP = "127.0.0.1"
localPort = 39450
remotePort = 39460
EOF
cat > "$p/compose.yaml" <<'EOF'
services:
  frpc:
    image: ghcr.io/fatedier/frpc@sha256:7a0a18bc9c83dc106a7e5213a890f521affdf90d595829c56b0ed8481377d50e
    command: ["-c", "/run/frp/frpc.toml"]
    user: "65532:65532"
    restart: unless-stopped
    network_mode: host
    read_only: true
    cap_drop: ["ALL"]
    security_opt: ["no-new-privileges:true"]
    pids_limit: 64
    mem_limit: 128m
    volumes:
      - "/srv/asa-ai-frp-h04/runtime:/run/frp:ro"
    logging:
      driver: json-file
      options: {max-size: "5m", max-file: "3"}
EOF
chown 65532:65532 "$p/runtime" "$p/runtime/"*
chmod 0700 "$p/runtime"
chmod 0600 "$p/runtime/"*
docker compose -p asa-ai-frp-h04 -f "$p/compose.yaml" config -q
docker compose -p asa-ai-frp-h04 -f "$p/compose.yaml" run --rm --no-deps frpc verify -c /run/frp/frpc.toml
H04_SETUP
docker compose -p asa-ai-frp-h03 -f "$H03_DIR/compose.yaml" config -q
docker compose -p asa-ai-frp-h03 -f "$H03_DIR/compose.yaml" run --rm --no-deps frps verify -c /run/frp/frps.toml
docker compose -p asa-ai-frp-h03 -f "$H03_DIR/compose.yaml" up -d --no-build --pull never
ssh04 'sudo -n docker compose -p asa-ai-frp-h04 -f /srv/asa-ai-frp-h04/compose.yaml up -d --no-build --pull never'
for i in $(seq 1 25); do
    if [[ $(curl -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:39460/mcp || true) == 401 ]]; then break; fi
    sleep 1
done
[[ $(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:39460/mcp) == 401 ]]
[[ $(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 -H 'Authorization: Bearer invalid' http://127.0.0.1:39460/mcp) == 401 ]]
curl -fsS --max-time 5 http://127.0.0.1:39460/.well-known/oauth-protected-resource/mcp | python3 -c 'import json,sys; assert json.load(sys.stdin)["resource"]=="https://ai-mcp.asa-lab.ru/mcp"'
curl -fsS --max-time 5 http://127.0.0.1:39460/.well-known/oauth-authorization-server | python3 -c 'import json,sys; assert json.load(sys.stdin)["issuer"].rstrip("/")=="https://ai-mcp.asa-lab.ru"'
trap - ERR
echo PRIVATE_FRP_OAUTH_PATH=PASS
docker compose -p asa-ai-frp-h03 -f "$H03_DIR/compose.yaml" ps
ssh04 'sudo -n docker compose -p asa-ai-frp-h04 -f /srv/asa-ai-frp-h04/compose.yaml ps'
