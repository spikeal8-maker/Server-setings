#!/usr/bin/env python3
"""Install a separate pinned OAuth gateway for a dedicated AI host.

Only localhost is used. No public route, firewall, Docker or 1Panel changes.
This gateway provides the existing 1Panel MCP tools, not an OS root shell.
The caller must explicitly identify the intended hostname and HTTPS domain.
"""
from __future__ import annotations
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import sys
import time

HOST = ""
DOMAIN = ""
BINARY = Path("/opt/server-settings/bin/asa-ai-mcp-auth-proxy")
EXPECTED_SHA = "114b57ca5cddf7206a6bd935bf1d8c342f10aab2ff6a0d76dad0840012178d15"
SOURCE_ENV = Path("/etc/server-settings/mcp.env")
GATEWAY_ENV = Path("/etc/server-settings/asa-ai-mcp-gateway.env")
OWNER_PASSWORD = Path("/var/lib/server-settings/asa-ai-mcp-owner-password")
UNIT = Path("/etc/systemd/system/asa-ai-mcp-oauth-gateway.service")
PORT = 39450


class GateError(Exception):
    pass


def require_state():
    import hashlib
    if os.geteuid() != 0 or socket.gethostname() != HOST:
        raise GateError("WRONG_HOST")
    if not BINARY.is_file() or BINARY.is_symlink() or BINARY.stat().st_uid != 0 or BINARY.stat().st_mode & 0o022:
        raise GateError("PINNED_BINARY_MISSING")
    h = hashlib.sha256()
    with BINARY.open("rb") as f:
        while b := f.read(1024 * 1024):
            h.update(b)
    if h.hexdigest() != EXPECTED_SHA:
        raise GateError("GATEWAY_BINARY_HASH_UNTRUSTED")
    if SOURCE_ENV.is_symlink() or not SOURCE_ENV.is_file():
        raise GateError("MCP_ENV_MISSING")
    if SOURCE_ENV.stat().st_uid != 0 or stat.S_IMODE(SOURCE_ENV.stat().st_mode) != 0o600:
        raise GateError("MCP_ENV_NOT_ROOT_ONLY")
    data = {}
    for line in SOURCE_ENV.read_text().splitlines():
        k,sep,value=line.partition("=")
        if sep:
            if k in data:
                raise GateError("DUPLICATE_ENV_KEY")
            data[k]=value
    if data.get("PANEL_HOST") != "http://127.0.0.1:19192" or data.get("MCP_ACCESS_LEVEL") not in {"readonly", "readwrite"}:
        raise GateError("OFFICIAL_MCP_MODE_UNEXPECTED")
    bearer=data.get("MCP_AUTH_TOKEN","")
    if not re.fullmatch(r"[a-fA-F0-9]{64}",bearer):
        raise GateError("OFFICIAL_MCP_BEARER_INVALID")
    return bearer


def local_get(port, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=7)
    try:
        conn.request("GET", path, headers=headers or {})
        with conn.getresponse() as res:
            return res.status, res.getheader("WWW-Authenticate", ""), res.read(16001)
    finally:
        conn.close()


def listeners(port):
    p = subprocess.run(["ss", "-H", "-ltn"], capture_output=True, text=True, check=True, timeout=7)
    return [line.split()[3] for line in p.stdout.splitlines()
            if len(line.split()) >= 5 and line.split()[3].endswith(f":{port}")]


def check_backend():
    if listeners(39443) != ["127.0.0.1:39443"]:
        raise GateError("BACKEND_NOT_LOOPBACK_ONLY")
    if local_get(39443, "/mcp")[0] != 401:
        raise GateError("BACKEND_MISSING_AUTH_NOT_401")


def check_local_gateway():
    resources=(
        ("/.well-known/oauth-protected-resource/mcp","resource",f"https://{DOMAIN}/mcp"),
        ("/.well-known/oauth-authorization-server","issuer",f"https://{DOMAIN}"),
    )
    for path,key,expected in resources:
        code, _, body = local_get(PORT, path)
        if code != 200 or len(body) > 16000:
            raise GateError("OAUTH_METADATA_HTTP")
        actual = str(json.loads(body).get(key,""))
        if (actual.rstrip("/") != expected if key == "issuer" else actual != expected):
            raise GateError("OAUTH_METADATA_RESOURCE_MISMATCH")
    for headers in ({}, {"Authorization": "Bearer invalid"}):
        code, challenge, _ = local_get(PORT, "/mcp", headers)
        if code != 401:
            raise GateError("MCP_UNAUTHORIZED_NOT_401")
        if f"https://{DOMAIN}/.well-known/oauth-protected-resource/mcp" not in challenge:
            raise GateError("OAUTH_401_CHALLENGE_INVALID")
    if listeners(PORT) != ["127.0.0.1:39450"]:
        raise GateError("GATEWAY_WAN_LISTENER_FORBIDDEN")


def install():
    bearer=require_state()
    check_backend()
    if any(p.exists() or p.is_symlink() for p in (GATEWAY_ENV,OWNER_PASSWORD,UNIT,Path("/var/lib/asa-ai-mcp-gateway"),Path("/var/lib/private/asa-ai-mcp-gateway"))):
        raise GateError("EXISTING_GATEWAY_CONFIGURATION_NO_OVERWRITE")
    envdir=GATEWAY_ENV.parent
    if envdir.is_symlink() or envdir.stat().st_uid!=0 or stat.S_IMODE(envdir.stat().st_mode) != 0o700:
        raise GateError("CONFIG_DIR_UNTRUSTED")
    secretsdir=OWNER_PASSWORD.parent
    if secretsdir.is_symlink() or secretsdir.stat().st_uid!=0 or stat.S_IMODE(secretsdir.stat().st_mode) != 0o700:
        raise GateError("SECRETS_DIR_UNTRUSTED")
    if listeners(PORT):
        raise GateError("LOOPBACK_PORT_IN_USE")

    # Only the AI host owner can read this generated password in a local terminal.
    # No password or MCP bearer goes into GitHub, issue comments or process args.
    password=secrets.token_urlsafe(40)
    env=(
        "LISTEN=127.0.0.1:39450\n"
        "NO_AUTO_TLS=true\n"
        f"EXTERNAL_URL=https://{DOMAIN}\n"
        "DATA_PATH=/var/lib/asa-ai-mcp-gateway\n"
        f"PASSWORD={password}\n"
        f"PROXY_BEARER_TOKEN={bearer}\n"
        "TRUSTED_PROXIES=127.0.0.1/32\n"
        "NO_PROVIDER_AUTO_SELECT=true\n"
    )
    unit = f"""[Unit]
Description=Independent ASA AI MCP OAuth Gateway (loopback only)
Wants=network-online.target
After=network-online.target server-settings-1panel-mcp.service
Requires=server-settings-1panel-mcp.service

[Service]
Type=simple
DynamicUser=yes
StateDirectory=asa-ai-mcp-gateway
StateDirectoryMode=0700
WorkingDirectory=/var/lib/asa-ai-mcp-gateway
EnvironmentFile=/etc/server-settings/asa-ai-mcp-gateway.env
ExecStart=/opt/server-settings/bin/asa-ai-mcp-auth-proxy --listen 127.0.0.1:39450 --no-auto-tls --external-url https://{DOMAIN} -- http://127.0.0.1:39443
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
MemoryMax=512M
TasksMax=256

[Install]
WantedBy=multi-user.target
"""
    def create_secure(path,contents,mode):
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
        with os.fdopen(fd,"w") as stream:
            os.fchmod(stream.fileno(),mode)
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
    created=[]
    started=False
    try:
        create_secure(GATEWAY_ENV,env,0o600);created.append(GATEWAY_ENV)
        create_secure(OWNER_PASSWORD,password+"\n",0o600);created.append(OWNER_PASSWORD)
        create_secure(UNIT,unit,0o644);created.append(UNIT)
        subprocess.run(["systemctl","daemon-reload"],check=True,capture_output=True,timeout=12)
        started=True
        subprocess.run(["systemctl","enable","--now",UNIT.name],check=True,capture_output=True,timeout=18)
        for i in range(12):
            time.sleep(1)
            try:
                check_local_gateway()
                print("AI_MCP_OAUTH_LOCAL_GATEWAY=PASS")
                print("UNAUTHENTICATED_MCP=401")
                print(f"OAUTH_RESOURCE=https://{DOMAIN}/mcp")
                print("LISTEN=127.0.0.1:39450")
                print("OWNER_PASSWORD_ROOT_ONLY_FILE=/var/lib/server-settings/asa-ai-mcp-owner-password")
                print("PUBLIC_1PANEL_MCP_ROUTE_NOT_MODIFIED=YES")
                return
            except Exception:
                continue
        raise GateError("LOCAL_GATEWAY_HEALTH_CHECK_FAILED")
    except BaseException:
        if started:
            # Keep credentials/configuration and state together for diagnosis; never
            # overwrite or destroy them on a failed health check.
            result=subprocess.run(["systemctl","disable","--now",UNIT.name],capture_output=True,timeout=20,check=False)
            if result.returncode:
                raise GateError("STOP_FAILED_INSPECT_LOCAL_SERVICE")
            print("GATEWAY_DISABLED_CONFIG_RETAINED_FOR_DIAGNOSIS",file=sys.stderr)
        else:
            for path in created:
                try: path.unlink()
                except OSError: pass
            subprocess.run(["systemctl","daemon-reload"],capture_output=True,timeout=10,check=False)
        raise


def main():
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--expected-host",required=True)
    parser.add_argument("--domain",required=True)
    args=parser.parse_args()
    global HOST, DOMAIN
    HOST, DOMAIN = args.expected_host, args.domain
    try:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", HOST):
            raise GateError("INVALID_HOST")
        if len(DOMAIN) > 253 or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", DOMAIN):
            raise GateError("INVALID_DNS_DOMAIN")
        require_state()
        check_backend()
        if not args.apply:
            print("PLAN: install pinned OAuth gateway on 127.0.0.1:39450 with independent root-only owner password; no public route.")
            print(f"EXPECTED_HOST={HOST} OAUTH_RESOURCE=https://{DOMAIN}/mcp")
            return 0
        install()
        return 0
    except (GateError, OSError, subprocess.SubprocessError) as e:
        reason=str(e) if isinstance(e,GateError) else type(e).__name__
        print("AI_MCP_OAUTH_GATEWAY_BLOCKED="+reason,file=sys.stderr)
        return 2

if __name__=="__main__":
    raise SystemExit(main())
