"""Compare a saved MCP tools/list response or JSON name array with the home snapshot."""
import json
import re
import sys
from pathlib import Path

SNAPSHOT = Path(__file__).resolve().parents[1] / 'snapshots/2026-12-26/asa-home-server.json'


def compare(payload, expected):
    if isinstance(payload, dict):
        payload = payload.get('result', payload)
        if not isinstance(payload, dict) or payload.get('nextCursor'):
            raise ValueError('Incomplete tool list')
        payload = payload.get('tools')
    if not isinstance(payload, list):
        raise ValueError('Expected a list')
    names = [entry.get('name') if isinstance(entry, dict) else entry for entry in payload]
    if not all(isinstance(n, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', n) for n in names):
        raise ValueError('Invalid tool name')
    if len(set(names)) != len(names):
        raise ValueError('Duplicate tool name')
    return sorted(set(expected) - set(names)), len(set(names) - set(expected))


def main():
    snapshot = json.loads(SNAPSHOT.read_text(encoding='utf-8'))
    expected = snapshot['server_tools']
    if len(set(expected)) != 33 or len(expected) != 33:
        raise ValueError('Invalid reference catalog')
    missing, extra = compare(json.load(sys.stdin), expected)
    print(json.dumps({'missing': missing, 'extra_count': extra}, ensure_ascii=False))
    return int(bool(missing or extra))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError):
        sys.exit('Invalid catalog or snapshot. Use a complete JSON tool list.')
