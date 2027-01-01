#!/usr/bin/python3 -I
"""One-time, opt-in PostgreSQL health check repair for the VM101 test site."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request

ROOT = Path('/srv/asa-h03')
PG = 'asa101-h03-postgres-1'
DC = ('docker', 'compose', '-p', 'asa101-h03', '-f', 'compose.yaml')
FILES = ('compose.yaml', 'services.json')
DATABASE = 'asalab_school_20261127_test'
OLD = 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
NEW = 'exec pg_isready -t 2 -U "$POSTGRES_USER" -d postgres'
VOLUME = 'asa101-h03_pgdata'
ENGINE = 'postgres:17.7-bookworm'
BACKUPS = Path('/var/backups/asa101-h03')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def call(*args, timeout=180, cwd=ROOT):
    env = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'HOME': '/root', 'LANG': 'C.UTF-8'}
    p = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    require(p.returncode == 0, f'{args[0]} {args[1]} failed (exit {p.returncode})')
    return p.stdout.strip()


def inspect():
    entry = json.loads(call('docker', 'inspect', PG))[0]
    labels = entry['Config']['Labels']
    require(labels['com.docker.compose.project'] == 'asa101-h03'
            and labels['com.docker.compose.service'] == 'postgres', 'Wrong project')
    volumes = [m.get('Name') for m in entry['Mounts']
               if m['Destination'] == '/var/lib/postgresql/data']
    require(volumes == [VOLUME], 'Unexpected PostgreSQL data volume')
    require('POSTGRES_DB=' + DATABASE in entry['Config']['Env'], 'Wrong running database')
    require(entry['State']['Health']['Status'] == 'healthy', 'PostgreSQL not healthy')
    return entry


def readiness():
    request = urllib.request.Request('http://127.0.0.1:24610/health/ready',
                                     headers={'Host': 'test.asa-lab.ru', 'X-Forwarded-Proto': 'https'})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=8) as r:
        data = json.load(r)
    require(data['status'] == 'ready' and data['deployment']['synchronized'], 'Site not ready')
    return data['deployment']['revision'], data['deployment']['schemaVersion']


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as t:
        t.write(data)
        t.flush()
        os.fsync(t.fileno())
    os.replace(t.name, path)


def verify(svc, meta, live, fixed):
    test, seconds = (NEW, 10) if fixed else (OLD, 3)
    expected = ['CMD-SHELL', test]
    check = live['Config']['Healthcheck']
    require(meta['digest'] == live['Image'], 'Image mismatch')
    require(check == meta['check'] and check['Test'] == expected
            and check['Timeout'] == seconds * 10**9, 'Live check or metadata drift')
    require(bool(live['HostConfig'].get('Init')) == fixed
            and bool(svc.get('init')) == fixed, 'Init drift')
    require(svc['healthcheck']['test'] == ['CMD-SHELL', test.replace('$', '$$')]
            and svc['healthcheck']['timeout'] in (f'{seconds}s', f'{seconds * 10**9}ns'),
            'Compose check drift')
    if fixed:
        require(call('docker', 'exec', PG, 'cat', '/proc/1/comm') == 'docker-init', 'Missing init')


def backup(original):
    folder = Path(tempfile.mkdtemp(prefix='pg-health-', dir=ROOT / 'updater'))
    print('CONFIG_BACKUP', folder, flush=True)
    for name, data in original.items():
        save(folder / name, data)
    previous = set(BACKUPS.glob('20??????T??????Z'))
    call('systemctl', 'start', 'asa101-h03-backup.service', timeout=2500)
    created = set(BACKUPS.glob('20??????T??????Z')) - previous
    require(len(created) == 1, 'Expected one new backup')
    path = created.pop()
    require(not path.is_symlink() and path.is_dir(), 'Invalid backup path')
    output = call('sha256sum', '-c', 'SHA256SUMS', cwd=path)
    require(set(output.splitlines()) == {f + ': OK' for f in ('pg.age', 'minio.age', 'settings.age')},
            'Incomplete backup')
    print('BACKUP_OK', path, flush=True)


def verify_compose():
    resolved = json.loads(call(*DC, 'config', '--format', 'json'))
    service = resolved['services']['postgres']
    require(service['image'] == ENGINE, 'Resolved image mismatch')
    mounts = service['volumes']
    require(resolved['volumes']['pgdata']['name'] == VOLUME
            and len(mounts) == 1 and mounts[0]['type'] == 'volume'
            and mounts[0]['source'] == 'pgdata'
            and mounts[0]['target'] == '/var/lib/postgresql/data'
            and not mounts[0].get('read_only')
            and not mounts[0].get('volume', {}).get('subpath'), 'Resolved volume mismatch')


def up():
    call(*DC, 'up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait',
         '--wait-timeout', '90', 'postgres')


def wait_ready(before):
    for _ in range(20):
        try:
            if readiness() == before:
                return
        except (OSError, RuntimeError, ValueError, KeyError):
            pass
        time.sleep(2)
    raise RuntimeError('Test site readiness or revision mismatch')


def repair(apply):
    state = call('systemctl', 'show', '-p', 'ActiveState', '--value', 'asa101-panel-update.service')
    require(state in ('failed', 'inactive'), 'Update running')
    before = readiness()
    original = {name: (ROOT / name).read_bytes() for name in FILES}
    spec, info = (json.loads(original[name]) for name in FILES)
    svc = spec['services']['postgres']
    live = inspect()
    require(svc['image'] == ENGINE and
            call('docker', 'image', 'inspect', '-f', '{{.Id}}', svc['image']) == live['Image'],
            'Unexpected PostgreSQL image')
    require(svc['environment']['POSTGRES_DB'] == DATABASE
            and svc['volumes'] == ['pgdata:/var/lib/postgresql/data'], 'Wrong database')
    verify_compose()
    fixed = bool(live['HostConfig'].get('Init'))
    verify(svc, info['postgres'], live, fixed)
    if fixed:
        print('Already configured')
        return
    require(shutil.disk_usage(ROOT).free > 16 * 1024**3, 'Not enough disk')
    if not apply:
        print('Plan: backup VM101 and recreate only postgres with init and a separate probe database')
        return
    backup(original)
    require(all((ROOT / f).read_bytes() == data for f, data in original.items())
            and inspect()['Id'] == live['Id'] and readiness() == before, 'Changed during backup')
    svc['init'] = True
    svc['healthcheck'].update(test=['CMD-SHELL', NEW.replace('$', '$$')], timeout='10s')
    info['postgres']['check'].update(Test=['CMD-SHELL', NEW], Timeout=10_000_000_000)
    started = False
    try:
        for name, value in zip(FILES, (spec, info)):
            save(ROOT / name, json.dumps(value, indent=2).encode())
        verify_compose()
        started = True
        up()
        verify(svc, info['postgres'], inspect(), True)
        wait_ready(before)
        print('HEALTH_OK', before)
    except BaseException:
        for name, data in original.items():
            save(ROOT / name, data)
        if started:
            verify_compose()
            up()
            old = json.loads(original[FILES[0]])['services']['postgres']
            verify(old, json.loads(original[FILES[1]])['postgres'], inspect(), False)
            wait_ready(before)
        print('Restored original config')
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    require(socket.gethostname() == 'asa-school-test-01' and os.geteuid() == 0, 'Only root on VM101')
    for path in (ROOT, ROOT / 'updater', *(ROOT / name for name in FILES)):
        require(path.resolve() == path and path.stat().st_uid == 0
                and not (path.stat().st_mode & 0o022), 'Unsafe configuration path')
    # Reuse the installed manager lock without creating a file in plan mode.
    with open('/run/lock/asa101-update.lock', 'rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        repair(args.apply)


if __name__ == '__main__':
    main()
