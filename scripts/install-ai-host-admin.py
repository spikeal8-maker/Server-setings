#!/usr/bin/env python3
"""Enroll the existing ASA AI Server MCP; plan by default, switch separately."""
import argparse
import contextlib
import gzip
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

sys.dont_write_bytecode = True
from asa_ops import ai_profile as ai
from asa_ops.admin_executor import (HOST_IDENTITY_FILE, STANDALONE_HOST, machine_id_hash,
                                    root_installation_identity, sync_directory)
from asa_ops.host_profile import HOST_ONLY, HOST_TOOLS, require, trusted_metadata
from asa_ops.official_http import OFFICIAL_TOOLS, OfficialHTTP, validate_catalog, validate_system_info
from asa_ops.store import OpsError

SOURCE = Path(__file__).resolve().parents[1]
MCP_ENV = ai.CONFIG_DIR / 'mcp.env'
CONFIG = ai.CONFIG_DIR / 'asa-operations.json'
ENV = CONFIG.with_suffix('.env')
EXECUTOR = ai.CONFIG_DIR / 'asa-admin-executor.json'
STATE = ai.STATE_DIR / 'asa-operations'
AUDIT = ai.STATE_DIR / 'asa-admin-executor'
RUNTIME = Path('/opt/server-settings/asa-operations')
RECEIPT = ai.ROOT / 'enrollment.json'
ROLLBACK = ai.ROOT / 'gateway-backup'
DROPIN = ai.GATEWAY_UNIT.with_suffix('.service.d') / '20-ai-host-admin.conf'
LEGACY = 'server-settings-1panel-mcp.service'
OPERATIONS = 'asa-operations.service'
EXECUTOR_UNITS = ('asa-admin-executor.socket', 'asa-admin-executor@.service')
PROOF = 'scripts/school-mcp-host-admin-acceptance.py'
INSTALL = 'scripts/install-asa-operations.sh'
MANIFEST_FORMAT = 'asa-ai-host-admin-source-v1'
BUNDLE_FILES = {INSTALL, PROOF, 'scripts/install-ai-host-admin.py',
                *(f'templates/{name}' for name in (OPERATIONS, *EXECUTOR_UNITS))}
DROPIN_TEXT = ('[Unit]\nAfter=asa-operations.service\n\n[Service]\nExecStart=\n'
               'ExecStart=' + ai.GATEWAY_COMMAND + 'http://127.0.0.1:39446\n')


def run(args, *, timeout=30):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout).stdout


def create(path, text, mode=0o600, gid=0):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        os.fchown(fd, 0, gid)
        os.fchmod(fd, mode)
        stream.write(text)
        stream.flush()
        os.fsync(fd)
    sync_directory(path.parent)


def replace(path, text):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
            sync_directory(path.parent)
        finally:
            temp.unlink(missing_ok=True)


def private(path):
    trusted_metadata(path)
    require(stat.S_IMODE(path.stat().st_mode) == 0o600, 'PRIVATE_FILE_MODE')
    return path.read_bytes().decode('utf-8')


def parse_env(text):
    values = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, sep, value = line.partition('=')
        require(sep and re.fullmatch(r'[A-Z][A-Z0-9_]*', key) and key not in values, 'ENV_FORMAT')
        values[key] = value
    return values


def bundle(output, sha):
    data = subprocess.check_output(['git', '-C', str(SOURCE), 'archive', sha, '--',
                                    *sorted(BUNDLE_FILES), 'scripts/asa_ops'])
    with tarfile.open(fileobj=io.BytesIO(data)) as source:
        files = {item.name: source.extractfile(item).read() for item in source
                 if item.isfile() and (item.name in BUNDLE_FILES or item.name.endswith('.py'))}
    require(BUNDLE_FILES <= files.keys(), 'BUNDLE_INCOMPLETE')
    manifest = {'format': MANIFEST_FORMAT, 'source_sha': sha,
                'files': {name: hashlib.sha256(content).hexdigest() for name, content in sorted(files.items())}}
    files['source-manifest.json'] = (json.dumps(manifest, indent=2) + '\n').encode()
    with output.open('xb') as raw, gzip.GzipFile(fileobj=raw, filename='', mode='wb', mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode='w') as destination:
            for name, content in sorted(files.items()):
                entry = tarfile.TarInfo(name)
                entry.size, entry.mode = len(content), 0o644
                destination.addfile(entry, io.BytesIO(content))
    return {'source_sha': sha, 'files': len(files) - 1,
            'archive_sha256': hashlib.sha256(output.read_bytes()).hexdigest()}


def verify_source(sha):
    manifest_path = SOURCE / 'source-manifest.json'
    trusted_metadata(manifest_path)
    manifest = json.loads(manifest_path.read_text())
    files = manifest.get('files')
    expected = BUNDLE_FILES | {p.relative_to(SOURCE).as_posix() for p in (SOURCE / 'scripts/asa_ops').glob('*.py')}
    require(manifest.get('format') == MANIFEST_FORMAT and manifest.get('source_sha') == sha
            and isinstance(files, dict) and files.keys() == expected, 'SOURCE_MANIFEST')
    for name, digest in files.items():
        path = SOURCE / name
        trusted_metadata(path)
        require(hashlib.sha256(path.read_bytes()).hexdigest() == digest, 'SOURCE_HASH')


@contextlib.contextmanager
def deployment_lock(apply):
    if not apply:
        yield
        return
    import fcntl
    trusted_metadata(ai.STATE_DIR, directory=True)
    descriptor = os.open(ai.STATE_DIR / '.asa-ai-host-admin.lock',
                         os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(descriptor)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o600,
                'INSTALL_LOCK_MODE')
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


def listeners(port):
    return [line.split()[3] for line in run(['ss', '-H', '-ltn']).splitlines()
            if line.split()[3].endswith(f':{port}')]


def active(unit):
    run(['systemctl', 'is-active', '--quiet', unit])


def wait_ready(check):
    for attempt in range(16):
        try:
            return check()
        except (OpsError, OSError, subprocess.SubprocessError):
            if attempt == 15:
                raise
            time.sleep(0.4)


def gateway_route(port):
    trusted_metadata(ai.GATEWAY_UNIT)
    props = dict(line.split('=', 1) for line in run([
        'systemctl', 'show', ai.GATEWAY_UNIT.name, '--property=FragmentPath,DropInPaths,ExecStart,EnvironmentFiles',
    ]).splitlines() if '=' in line)
    argv = re.search(r'argv\[\]=(.*?) ;', props.get('ExecStart', ''))
    require(props.get('FragmentPath') == str(ai.GATEWAY_UNIT)
            and props.get('DropInPaths', '') == (str(DROPIN) if port == 39446 else '')
            and props.get('EnvironmentFiles') == str(ai.GATEWAY_ENV) + ' (ignore_errors=no)'
            and argv is not None and argv.group(1) == ai.GATEWAY_COMMAND + f'http://127.0.0.1:{port}',
            'GATEWAY_EFFECTIVE_ROUTE_DRIFT')
    active(ai.GATEWAY_UNIT.name)
    require(listeners(39450) == ['127.0.0.1:39450'], 'GATEWAY_LISTENER')


def baseline():
    active(LEGACY)
    gateway_route(39443)
    require(listeners(39443) == ['127.0.0.1:39443'], 'OFFICIAL_LISTENER')
    mcp, gateway = parse_env(private(MCP_ENV)), parse_env(private(ai.GATEWAY_ENV))
    require(mcp.get('MCP_ACCESS_LEVEL') == 'full' and mcp.get('PANEL_HOST') == 'http://127.0.0.1:19192'
            and mcp.get('PANEL_ACCESS_TOKEN'), 'OFFICIAL_FULL_MCP_REQUIRED')
    token = mcp.get('MCP_AUTH_TOKEN', '')
    require(gateway.get('EXTERNAL_URL') == ai.ORIGIN and gateway.get('DATA_PATH') == ai.GATEWAY_STORAGE
            and gateway.get('LISTEN') == '127.0.0.1:39450' and gateway.get('NO_AUTO_TLS') == 'true'
            and gateway.get('PROXY_BEARER_TOKEN') == token
            and token and gateway.get('PASSWORD') == private(ai.OWNER_PASSWORD).strip()
            and gateway.get('PASSWORD') and Path(ai.GATEWAY_STORAGE).is_dir(), 'GATEWAY_IDENTITY')
    official = OfficialHTTP(token)
    validate_catalog(official.request('tools/list', {}), OFFICIAL_TOOLS)
    validate_system_info(official.request('tools/call', {'name': 'get_system_info', 'arguments': {}}))
    return token


def no_workers():
    dbfile = STATE / 'operations.sqlite3'
    if dbfile.exists():
        with contextlib.closing(sqlite3.connect(dbfile.as_uri() + '?mode=ro', uri=True)) as db:
            require(not db.execute("SELECT 1 FROM operations WHERE status IN ('queued','running','recovery_required')").fetchone(),
                    'ACTIVE_OR_INTERRUPTED_OPERATION')


def container_state():
    ids = run(['docker', 'ps', '-q', '--no-trunc']).split()
    if not ids:
        return []
    selected = '{{.Id}} {{.Name}} {{.Image}} {{.State.StartedAt}} {{.RestartCount}} {{.State.Status}}'
    return sorted(run(['docker', 'inspect', '--format', selected, *ids]).splitlines())


def preflight():
    for tool in ('bash', 'docker', 'runuser', 'ss', 'systemctl', 'setfacl', 'useradd'):
        require(shutil.which(tool), 'DEPENDENCY_' + tool.upper())
    for path in (ai.CONFIG_DIR, ai.STATE_DIR, ai.SYSTEMD, RUNTIME.parent):
        trusted_metadata(path, directory=True)
    require(not listeners(39446), 'BACKEND_PORT_IN_USE')
    no_workers()
    for path in (CONFIG, ENV, EXECUTOR, ai.ROOT, RUNTIME, STATE, AUDIT,
                 *(ai.SYSTEMD / name for name in (OPERATIONS, *EXECUTOR_UNITS))):
        require(not os.path.lexists(path), 'EXISTING_ADMIN_CONFIGURATION')
    for name in (OPERATIONS, *EXECUTOR_UNITS):
        # systemctl show accepts an instance of a template, not the bare @.service.
        instance = name.replace('@.', '@preflight.')
        unit = run(['systemctl', 'show', instance, '--property=LoadState', '--value']).strip()
        require(unit == 'not-found', 'EXISTING_ADMIN_UNIT')
    machine_id_hash()
    return baseline(), container_state()


def private_acceptance():
    active(OPERATIONS)
    active(EXECUTOR_UNITS[0])
    require(listeners(39446) == ['127.0.0.1:39446'], 'BACKEND_LISTENER')
    env = parse_env(private(ENV))
    token = env['ASA_OPS_TOKEN']
    identity = root_installation_identity(json.loads(private(EXECUTOR)))

    def rpc(method, params, bearer=token):
        connection = http.client.HTTPConnection('127.0.0.1', 39446, timeout=65)
        try:
            headers = {'Content-Type': 'application/json'}
            if bearer:
                headers['Authorization'] = 'Bearer ' + bearer
            connection.request('POST', '/mcp', json.dumps({'jsonrpc': '2.0', 'id': 1,
                               'method': method, 'params': params}), headers)
            with connection.getresponse() as response:
                if bearer != token:
                    require(response.status == 401, 'PRIVATE_AUTHORIZATION')
                    return {}
                body = response.read(4 * 1024 * 1024 + 1)
                require(response.status == 200 and len(body) <= 4 * 1024 * 1024, 'PRIVATE_HTTP')
                result = json.loads(body)
                require(result.get('id') == 1 and isinstance(result.get('result'), dict), 'PRIVATE_RPC')
                return result['result']
        finally:
            connection.close()

    rpc('tools/list', {}, None)
    rpc('tools/list', {}, 'invalid')
    init = rpc('initialize', {})
    require(init.get('serverInfo', {}).get('name') == 'asa-host-admin', 'PRIVATE_BACKEND_IDENTITY')
    validate_catalog(rpc('tools/list', {}), OFFICIAL_TOOLS | HOST_TOOLS)
    result = rpc('tools/call', {'name': 'asa_admin_status', 'arguments': {'installation_id': ai.INSTALLATION}})
    content = result.get('structuredContent') or {}
    status = content.get('data') or {}
    require(content.get('ok') is True and status.get('uid') == 0 and status.get('hostname') == ai.HOST
            and status.get('installation_id') == ai.INSTALLATION
            and status.get('installation_instance_id') == identity['instanceId'], 'PRIVATE_ROOT_IDENTITY')
    return token


def enroll(sha, official_token, containers):
    import grp
    import pwd

    try:
        owner = pwd.getpwnam(ai.SERVICE_USER)
    except KeyError:
        run(['useradd', '--system', '--user-group', '--home-dir', '/nonexistent',
             '--shell', '/usr/sbin/nologin', ai.SERVICE_USER])
        owner = pwd.getpwnam(ai.SERVICE_USER)
    group = grp.getgrgid(owner.pw_gid)
    require(owner.pw_uid > 0 and owner.pw_gid > 0 and owner.pw_shell == '/usr/sbin/nologin'
            and group.gr_name == ai.SERVICE_USER and not set(group.gr_mem) - {ai.SERVICE_USER}
            and set(os.getgrouplist(ai.SERVICE_USER, owner.pw_gid)) == {owner.pw_gid},
            'DEDICATED_SERVICE_ACCOUNT')
    ai.ROOT.mkdir(mode=0o755)
    AUDIT.mkdir(mode=0o700)
    instance = secrets.token_hex(16)
    identity = {'format': STANDALONE_HOST, 'instanceId': instance, 'hostname': ai.HOST,
                'installation_id': ai.INSTALLATION, 'machine_id_sha256': machine_id_hash()}
    create(ai.ROOT / HOST_IDENTITY_FILE, json.dumps(identity) + '\n')
    install = {'id': ai.INSTALLATION, 'root': str(ai.ROOT), 'owner_uid': 0,
               'installation_instance_id': instance, 'state_root': str(STATE)}
    config = {'identity_kind': STANDALONE_HOST, 'operations_mode': HOST_ONLY, 'hostname': ai.HOST,
              'service_uid': owner.pw_uid, 'host_admin_enabled': True, 'port': 39446, 'installation': install}
    executor = {'enabled': True, 'operations_mode': HOST_ONLY, 'identity_kind': STANDALONE_HOST,
                'hostname': ai.HOST, 'owner_uid': owner.pw_uid, 'installation_id': ai.INSTALLATION,
                'root': str(ai.ROOT), 'installation_instance_id': instance,
                'secret_files': [str(path) for path in (MCP_ENV, ENV, ai.GATEWAY_ENV,
                    ai.OWNER_PASSWORD, ai.STATE_DIR / '1panel-api.key')]}
    try:
        run(['setfacl', '-m', f'u:{ai.SERVICE_USER}:--x', str(ai.CONFIG_DIR)])
        create(CONFIG, json.dumps(config, indent=2) + '\n', 0o640, owner.pw_gid)
        create(ENV, f'ASA_OFFICIAL_MCP_TOKEN={official_token}\nASA_OPS_TOKEN={secrets.token_hex(32)}\n')
        create(EXECUTOR, json.dumps(executor, indent=2) + '\n')
        for name in EXECUTOR_UNITS:
            text = (SOURCE / 'templates' / name).read_text()
            text = text.replace('SocketUser=admins', 'SocketUser=' + ai.SERVICE_USER)
            text = text.replace('SocketGroup=admins', 'SocketGroup=' + group.gr_name)
            create(ai.SYSTEMD / name, text, 0o644)
        run(['bash', str(SOURCE / INSTALL), '--apply'], timeout=120)
        run(['systemctl', 'enable', '--now', EXECUTOR_UNITS[0]])
        wait_ready(private_acceptance)
        require(container_state() == containers, 'CONTAINERS_CHANGED')
        create(RECEIPT, json.dumps({'source_sha': sha, 'installation_id': ai.INSTALLATION,
                                    'before_containers': containers}, indent=2) + '\n')
    except BaseException:
        for name in (OPERATIONS, EXECUTOR_UNITS[0]):
            subprocess.run(['systemctl', 'disable', '--now', name], capture_output=True, timeout=30, check=False)
        raise
    return {'status': 'PASS', 'private_tools': 16, 'root_uid': 0, 'containers_unchanged': True}


def public_proof(mode):
    try:
        value = json.loads(run([sys.executable, '-B', str(SOURCE / PROOF), '--ai-server', mode, '--apply'],
                               timeout=260))
    except subprocess.CalledProcessError as error:
        try:
            code = json.loads(error.stderr).get('code', '')
        except (ValueError, AttributeError):
            code = ''
        raise OpsError('PUBLIC_PROOF_' + code if re.fullmatch('[A-Za-z0-9_]+', code) else 'PUBLIC_PROOF_FAILED',
                       'Public OAuth/MCP proof failed') from None
    require(value.get('status') == 'PASS', 'PUBLIC_PROOF_FAILED')
    return value


def restart_gateway():
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'restart', ai.GATEWAY_UNIT.name])


def rollback_gateway():
    trusted_metadata(ROLLBACK, directory=True)
    require(stat.S_IMODE(ROLLBACK.stat().st_mode) == 0o700, 'ROLLBACK_DIRECTORY_MODE')
    before = private(ROLLBACK / 'gateway.env.before')
    after = private(ROLLBACK / 'gateway.env.switched')
    current = private(ai.GATEWAY_ENV)
    trusted_metadata(ai.GATEWAY_UNIT)
    require(current in (before, after)
            and ai.GATEWAY_UNIT.read_text() == private(ROLLBACK / 'gateway.service.before'), 'GATEWAY_EDIT_CONFLICT')
    if os.path.lexists(DROPIN):
        trusted_metadata(DROPIN)
        require(DROPIN.read_text() == DROPIN_TEXT, 'GATEWAY_DROPIN_CONFLICT')
    if current != before:
        replace(ai.GATEWAY_ENV, before)
    DROPIN.unlink(missing_ok=True)
    if DROPIN.parent.is_dir():
        sync_directory(DROPIN.parent)
    restart_gateway()
    wait_ready(lambda: gateway_route(39443))
    baseline()


def switch_gateway(sha):
    receipt = json.loads(private(RECEIPT))
    require(receipt.get('source_sha') == sha and receipt.get('installation_id') == ai.INSTALLATION,
            'ENROLLMENT_RELEASE_MISMATCH')
    no_workers()
    token = private_acceptance()
    baseline()
    require(not os.path.lexists(DROPIN), 'EXISTING_GATEWAY_SWITCH')
    original = private(ai.GATEWAY_ENV)
    original_unit = ai.GATEWAY_UNIT.read_text()
    changed, count = re.subn(r'(?m)^PROXY_BEARER_TOKEN=[^\r\n]*', 'PROXY_BEARER_TOKEN=' + token, original)
    require(count == 1 and original != changed, 'GATEWAY_TOKEN_FIELD')
    proof_before = public_proof('baseline')
    require(container_state() == receipt['before_containers'], 'CONTAINERS_CHANGED')
    backups = {'gateway.env.before': original, 'gateway.env.switched': changed,
               'gateway.service.before': original_unit, 'mcp.env.before': private(MCP_ENV)}
    if os.path.lexists(ROLLBACK):
        trusted_metadata(ROLLBACK, directory=True)
        require(stat.S_IMODE(ROLLBACK.stat().st_mode) == 0o700
                and all(private(ROLLBACK / name) == text for name, text in backups.items()), 'ROLLBACK_BACKUP_DRIFT')
    else:
        ROLLBACK.mkdir(mode=0o700)
        sync_directory(ROLLBACK.parent)
        for name, content in backups.items():
            create(ROLLBACK / name, content)
    DROPIN.parent.mkdir(mode=0o755, exist_ok=True)
    trusted_metadata(DROPIN.parent, directory=True)
    sync_directory(DROPIN.parent.parent)
    require(private(ai.GATEWAY_ENV) == original and ai.GATEWAY_UNIT.read_text() == original_unit,
            'GATEWAY_EDIT_CONFLICT')
    try:
        create(DROPIN, DROPIN_TEXT, 0o644)
        replace(ai.GATEWAY_ENV, changed)
        restart_gateway()
        wait_ready(lambda: gateway_route(39446))
        proof_after = public_proof('full')
        require(container_state() == receipt['before_containers'], 'CONTAINERS_CHANGED')
    except BaseException:
        rollback_gateway()
        raise
    return {'status': 'PASS', 'public_baseline': proof_before, 'public_backend': proof_after,
            'containers_unchanged': True, 'rollback_directory': str(ROLLBACK)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--bundle', type=Path, metavar='ARCHIVE.tar.gz')
    actions.add_argument('--switch-gateway', action='store_true')
    actions.add_argument('--rollback-gateway', action='store_true')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--enable-full-admin', action='store_true')
    parser.add_argument('--expected-host')
    parser.add_argument('--source-sha')
    args = parser.parse_args(argv)
    on_host = getattr(os, 'geteuid', lambda: -1)() == 0 and socket.gethostname() == ai.HOST
    try:
        if args.bundle or args.apply or on_host:
            require(re.fullmatch(r'[a-f0-9]{40}', args.source_sha or ''), 'EXACT_SOURCE_SHA_REQUIRED')
        if args.bundle:
            require(not args.apply, 'BUNDLE_IS_LOCAL_ONLY')
            result = bundle(args.bundle, args.source_sha)
        elif not args.apply and not on_host:
            result = {'mode': 'plan', 'hostname': ai.HOST, 'installation_id': ai.INSTALLATION,
                      'tools': 16, 'live_preflight': 'not_run'}
        else:
            if args.apply:
                require(on_host and args.expected_host == ai.HOST, 'EXACT_ROOT_HOST_REQUIRED')
                require(args.rollback_gateway or args.enable_full_admin, 'EXPLICIT_FULL_ADMIN_REQUIRED')
            verify_source(args.source_sha)
            with deployment_lock(args.apply):
                if args.rollback_gateway:
                    if args.apply:
                        rollback_gateway()
                        result = public_proof('baseline')
                    else:
                        trusted_metadata(ROLLBACK, directory=True)
                        result = {'mode': 'plan', 'rollback_backup_present': True}
                elif args.switch_gateway:
                    if args.apply:
                        result = switch_gateway(args.source_sha)
                    else:
                        private_acceptance()
                        baseline()
                        no_workers()
                        result = {'mode': 'plan', 'private_tools': 16, 'legacy_tools': 11}
                else:
                    token, containers = preflight()
                    result = enroll(args.source_sha, token, containers) if args.apply else {
                        'mode': 'plan', 'live_preflight': 'PASS', 'legacy_tools': 11,
                        'containers_before': len(containers), 'backend_port_available': 39446}
        print(json.dumps({'hostname': ai.HOST, **result}))
        return 0
    except (OpsError, OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as error:
        code = error.code if isinstance(error, OpsError) else type(error).__name__
        print(json.dumps({'status': 'BLOCKED', 'code': code}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
