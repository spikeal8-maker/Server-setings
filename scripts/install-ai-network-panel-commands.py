#!/usr/bin/env python3
"""H04 only: add a native 1Panel group of read-only network diagnostics.
Default is plan. No router, firewall, DNS, Compose or existing group changes.
"""
import argparse
import importlib.util
import os
import socket

GROUP = "ASA · 05 Сеть и FRP"
COMMANDS = {
    "05 / 01 · Интерфейсы и шлюзы": "ip -br addr; ip -4 route show default; ip -6 route show default; ip rule show",
    "05 / 02 · DNS и интернет": "resolvectl dns; for d in github.com login.tailscale.com ai-mcp.asa-lab.ru; do timeout 6 resolvectl query --type=A \"$d\" || true; done",
    "05 / 03 · Tailscale и школа": "tailscale status; for n in asa-school-01 asa-school-serv; do tailscale ping --c=2 --timeout=4s \"$n\" || true; done",
    "05 / 04 · FRP — контейнер и соединения": "sudo -n docker ps --filter name=asa-ai-frp --format '{{.Names}} | {{.Status}} | {{.Ports}}'; sudo -n ss -tnpH | grep frpc || true",
    "05 / 05 · FRP — внешний H03 и Selectel": "python3 -c \"import socket; exec('for name,host,port in [(\\\"H03 HTTPS\\\",\\\"94.29.44.211\\\",443),(\\\"H03 FRP\\\",\\\"94.29.44.211\\\",7001),(\\\"Selectel FRP\\\",\\\"161.104.46.160\\\",7000),(\\\"Selectel HTTPS\\\",\\\"161.104.46.160\\\",443)]:\\n try:\\n  with socket.create_connection((host,port),timeout=4): print(name,port,\\\"TCP OK\\\")\\n except OSError as e: print(name,port,type(e).__name__)')\"",
    "05 / 06 · AI API и защищённый MCP": "for url in http://127.0.0.1:8080/health http://127.0.0.1:8188/system_stats http://127.0.0.1:39450/mcp https://ai-mcp.asa-lab.ru/mcp; do printf '%s ' \"$url\"; curl --max-time 6 -sS -o /dev/null -w '%{http_code}\\n' \"$url\" || true; done",
    "05 / 07 · Автозапуск и ошибки": "systemctl --failed --no-pager; for s in docker tailscaled ssh.socket 1panel-agent systemd-networkd systemd-resolved ufw; do printf '%s ' \"$s\"; systemctl is-enabled \"$s\"; systemctl is-active \"$s\"; done; sudo -n docker ps --format '{{.Names}} | {{.Status}}'",
}
def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def install(panel, apply=False):
    groups = panel.post("/core/groups/search", {"type": "command"}) or []
    matches = [g for g in groups if g.get("name") == GROUP]
    require(len(matches) <= 1, "duplicate native network group")
    group = matches[0] if matches else None
    existing = panel.post("/core/commands/list", {"type": "command"}) or []
    for name, command in COMMANDS.items():
        found = [c for c in existing if c.get("name") == name]
        require(len(found) <= 1, "duplicate command: " + name)
        if found:
            require(group and found[0]["groupID"] == group["id"] and found[0]["command"] == command, "existing command differs: " + name)
    if not group:
        print("GROUP_CREATE", GROUP)
        if apply:
            panel.post("/core/groups", {"id": 0, "name": GROUP, "type": "command"})
            matches = [g for g in (panel.post("/core/groups/search", {"type": "command"}) or []) if g.get("name") == GROUP]
            require(len(matches) == 1, "group create readback mismatch")
            group = matches[0]
    for name, command in COMMANDS.items():
        if not any(c.get("name") == name for c in existing):
            print("COMMAND_CREATE", name)
            if apply:
                panel.post("/core/commands", {"id": 0, "type": "command", "groupID": group["id"], "name": name, "command": command})
    if apply:
        items = panel.post("/core/commands/list", {"type": "command"}) or []
        found = {c["name"]: c["command"] for c in items if c.get("groupID") == group["id"] and c.get("name") in COMMANDS}
        require(found == COMMANDS, "native command readback mismatch")
        tree = panel.post("/core/commands/tree", {"type": "command"}) or []
        matches = [x for x in tree if x.get("label") == GROUP]
        require(len(matches) == 1 and len(matches[0].get("children") or []) >= len(COMMANDS), "native tree readback mismatch")
        print("NATIVE_NETWORK_COMMANDS_PASS", group["id"], len(found))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    require(socket.gethostname() == "asa-ai-server" and os.geteuid() == 0, "wrong host or user")
    spec = importlib.util.spec_from_file_location("panel", "/srv/asa-ai/config/ai-server-1panel-compose.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    install(module.Panel(), args.apply)

if __name__ == "__main__":
    main()
