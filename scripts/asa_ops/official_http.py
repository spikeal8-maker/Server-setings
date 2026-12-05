"""MCP client for the existing loopback-only 1Panel service on standalone hosts."""
import http.client
import json
import os
import re

from .store import OpsError

PROTOCOL = '2025-03-26'
LIMIT = 4 * 1024 * 1024
OFFICIAL_TOOLS = frozenset({
    'get_dashboard_info', 'get_system_info', 'list_installed_apps', 'list_websites',
    'create_website', 'list_ssls', 'create_ssl', 'list_databases', 'create_database',
    'install_mysql', 'install_openresty',
})


def validate_catalog(value, expected):
    items = value.get('tools')
    if not (isinstance(items, list) and len(items) == len(expected) and not value.get('nextCursor')
            and all(isinstance(item, dict) and isinstance(item.get('name'), str)
                    and isinstance(item.get('inputSchema'), dict)
                    and item['inputSchema'].get('type') == 'object' for item in items)
            and {item['name'] for item in items} == expected):
        raise OpsError('MCP_TOOLSET', 'Unexpected MCP tool names or schemas')


def validate_system_info(result):
    value = result.get('structuredContent')
    if result.get('isError') or not isinstance(value, dict) or value.get('code') != 200:
        raise OpsError('PANEL_SYSTEM_INFO', '1Panel system information API did not return code 200')


def response_message(response, ident):
    if response.headers.get_content_type() == 'application/json':
        raw = response.read(LIMIT + 1)
        if len(raw) <= LIMIT:
            return json.loads(raw)
    elif response.headers.get_content_type() == 'text/event-stream':
        remaining = LIMIT
        data = []
        while remaining > 0:
            line = response.readline(remaining + 1)
            if not line or len(line) > remaining:
                break
            remaining -= len(line)
            if line.startswith(b'data:'):
                data.append(line[5:].strip())
            elif not line.strip() and data:
                value = json.loads(b'\n'.join(data))
                if isinstance(value, dict) and value.get('id') == ident:
                    return value
                data.clear()
    raise OpsError('OFFICIAL_RESPONSE', 'Invalid or oversized 1Panel MCP response')


class OfficialHTTP:
    """Create a fresh session per call so expired sessions cannot replay writes."""

    def __init__(self, token=None):
        self.token = os.environ.get('ASA_OFFICIAL_MCP_TOKEN', '') if token is None else token
        if not re.fullmatch(r'[a-fA-F0-9]{64}', self.token):
            raise OpsError('OFFICIAL_TOKEN', 'Missing official MCP loopback credential')

    def exchange(self, headers, method=None, params=None, ident=None):
        connection = http.client.HTTPConnection('127.0.0.1', 39443, timeout=60 if ident == 2 else 5)
        try:
            if method is None:
                connection.request('DELETE', '/mcp', headers=headers)
            else:
                message = {'jsonrpc': '2.0', 'method': method, 'params': params}
                if ident is not None:
                    message['id'] = ident
                connection.request('POST', '/mcp', json.dumps(message), headers)
            with connection.getresponse() as response:
                if method is None:
                    return
                if ident is None and response.status in (200, 202, 204):
                    return
                if response.status == 200 and ident is not None:
                    value = response_message(response, ident)
                    if (isinstance(value, dict) and value.get('jsonrpc') == '2.0' and value.get('id') == ident
                            and 'error' not in value and isinstance(value.get('result'), dict)):
                        return value['result'], response.getheader('Mcp-Session-Id')
                raise OpsError('OFFICIAL_ERROR', '1Panel MCP rejected the request; call not automatically repeated')
        except (OSError, http.client.HTTPException, ValueError):
            raise OpsError('OFFICIAL_TRANSPORT', '1Panel MCP transport failed; call not automatically repeated') from None
        finally:
            connection.close()

    def request(self, method, params):
        headers = {'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json',
                   'Accept': 'application/json, text/event-stream'}
        result, session = self.exchange(headers, 'initialize', {
            'protocolVersion': PROTOCOL, 'capabilities': {},
            'clientInfo': {'name': 'asa-host-admin', 'version': '1'},
        }, 1)
        if session:
            headers['Mcp-Session-Id'] = session
        try:
            if result.get('protocolVersion') != PROTOCOL:
                raise OpsError('OFFICIAL_PROTOCOL', 'Incompatible 1Panel MCP protocol')
            headers['MCP-Protocol-Version'] = PROTOCOL
            self.exchange(headers, 'notifications/initialized', {})
            result, _ = self.exchange(headers, method, params, 2)
            return result
        finally:
            if session:
                try:
                    self.exchange(headers)
                except OpsError:
                    pass
