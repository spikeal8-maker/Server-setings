#!/usr/bin/python3 -I
"""Correct only the two progress messages on the pinned VM101 manager."""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile

MANAGER = Path('/srv/asa-h03/updater/manager.py')
LOCK = '/run/lock/asa101-update.lock'
SHA = '1c5dc0f6e5939ace048ebb5fd27bea829ab11266a0ba69b3553c0b42cc029aa0'
OLD = 'Проверяю сборку и тесты GitHub Actions для выбранного выпуска…'
NEW = 'Проверяю допуск выпуска по результатам GitHub Actions…'
PROBE = "  ensure(probe()['revision']==rev,'Неверная версия после установки')"
LOG = "  log('Проверяю сервисы тестового сайта…')"


def idle():
    state = subprocess.check_output(['/usr/bin/systemctl', 'show', '-p', 'LoadState', '-p', 'ActiveState',
                                     'asa101-panel-update.service'], text=True, timeout=10).splitlines()
    if 'LoadState=loaded' not in state or not {'ActiveState=inactive', 'ActiveState=failed'}.intersection(state):
        raise SystemExit('Служба обновления занята или недоступна')


def edit(data):
    source = data.decode()
    if (hashlib.sha256(data).hexdigest() != SHA or source.count(OLD) != 1
            or source.splitlines().count(PROBE) != 1 or LOG in source):
        raise SystemExit('Неизвестная версия manager.py. Изменений нет.')
    lines = source.replace(OLD, NEW).splitlines(keepends=True)
    lines.insert(source.splitlines().index(PROBE), LOG + '\n')
    result = ''.join(lines)
    compile(result, str(MANAGER), 'exec')
    return result.encode()


def patch(apply):
    idle()
    original = MANAGER.read_bytes()
    updated = edit(original)
    print('VM101 · только две подписи этапов · SHA-256', hashlib.sha256(updated).hexdigest())
    if not apply:
        return
    with tempfile.NamedTemporaryFile(dir=MANAGER.parent, prefix='manager.before-labels.', delete=False) as backup:
        backup.write(original)
        backup.flush()
        os.fsync(backup.fileno())
    print('Копия', backup.name)
    with tempfile.TemporaryDirectory(dir=MANAGER.parent) as tmp:
        candidate = Path(tmp) / 'manager.py'
        with candidate.open('xb') as f:
            f.write(updated)
            f.flush()
            os.fchmod(f.fileno(), 0o700)
            os.fsync(f.fileno())
        idle()
        if MANAGER.read_bytes() != original or Path(backup.name).read_bytes() != original:
            raise SystemExit('Файлы изменились во время проверки')
        candidate.replace(MANAGER)


def run(apply):
    if socket.gethostname() != 'asa-school-test-01' or os.geteuid() != 0 or os.getegid() != 0:
        raise SystemExit('Только root на VM101')
    for path, kind in ((MANAGER.parent, stat.S_IFDIR), (MANAGER, stat.S_IFREG)):
        info = path.lstat()
        if path.resolve() != path or (info.st_uid, info.st_gid, info.st_mode) != (0, 0, kind | 0o700):
            raise SystemExit('Проверьте владельца и права менеджера VM101')
    with os.fdopen(os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0:
            raise SystemExit('Неверный файл блокировки')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        patch(apply)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    os.umask(0o077)
    run(parser.parse_args().apply)
