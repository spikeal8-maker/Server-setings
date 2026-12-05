"""Deployment identity and existing publication for ASA AI Server (H04)."""
from pathlib import Path

HOST = INSTALLATION = 'asa-ai-server'
SERVICE_USER = 'asa-ai-mcp-admin'
ORIGIN = 'https://ai-mcp.asa-lab.ru'
SYSTEMD = Path('/etc/systemd/system')
CONFIG_DIR = Path('/etc/server-settings')
STATE_DIR = Path('/var/lib/server-settings')
ROOT = STATE_DIR / 'asa-ai-host-admin'
GATEWAY_ENV = CONFIG_DIR / 'asa-ai-mcp-gateway.env'
GATEWAY_UNIT = SYSTEMD / 'asa-ai-mcp-oauth-gateway.service'
OWNER_PASSWORD = STATE_DIR / 'asa-ai-mcp-owner-password'
GATEWAY_STORAGE = '/var/lib/asa-ai-mcp-gateway'
GATEWAY_COMMAND = ('/opt/server-settings/bin/asa-ai-mcp-auth-proxy --listen 127.0.0.1:39450 '
                   '--no-auto-tls --external-url ' + ORIGIN + ' -- ')
