import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

script = Path(__file__).resolve().parents[1] / 'scripts/vm101/progress_labels.py'
spec = importlib.util.spec_from_file_location('vm101_labels', script)
labels = importlib.util.module_from_spec(spec)
spec.loader.exec_module(labels)


class Labels(unittest.TestCase):
    def test_existing_update_lock_blocks_even_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manager.py'
            path.touch(mode=0o700)
            with (path.parent / 'lock').open('wb') as lock:
                labels.fcntl.flock(lock, labels.fcntl.LOCK_EX)
                with patch.object(labels, 'MANAGER', path), patch.object(labels, 'LOCK', lock.name), \
                        patch.object(labels.socket, 'gethostname', return_value='asa-school-test-01'), \
                        patch.object(labels.os, 'geteuid', return_value=0), patch.object(labels.os, 'getegid', return_value=0), \
                        patch.object(labels.os, 'fstat', return_value=Mock(st_uid=0, st_mode=0o100600)), \
                        patch.object(Path, 'lstat', lambda p: Mock(st_uid=0, st_gid=0, st_mode=p.stat().st_mode)), \
                        self.assertRaises(BlockingIOError):
                    labels.run(False)

    def test_only_log_messages_change_and_backup_is_private(self):
        source = f"def update():\n  log('{labels.OLD}')\n  install()\n{labels.PROBE}\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manager.py'
            path.write_bytes(source.encode())
            expected = source.replace(labels.OLD, labels.NEW).replace(labels.PROBE, labels.LOG + '\n' + labels.PROBE)
            with patch.object(labels, 'MANAGER', path), patch.object(labels, 'idle'), \
                    patch.object(labels, 'SHA', hashlib.sha256(source.encode()).hexdigest()):
                labels.patch(False)
                self.assertEqual(list(path.parent.iterdir()), [path])
                labels.patch(True)
                backup, = path.parent.glob('manager.before-labels.*')
                self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
                self.assertEqual(backup.read_bytes(), source.encode())
                self.assertEqual(path.stat().st_mode & 0o777, 0o700)
                self.assertEqual(path.read_bytes(), expected.encode())
                with self.assertRaises(SystemExit):
                    labels.patch(True)

    def test_refuse_wrong_host_busy_service_unknown_source_and_duplicate(self):
        with patch.object(labels.socket, 'gethostname', return_value='asa-school-01'), self.assertRaises(SystemExit):
            labels.run(True)
        with patch.object(labels.subprocess, 'check_output', return_value='LoadState=loaded\nActiveState=active\n'), \
                self.assertRaises(SystemExit):
            labels.patch(True)
        data = (labels.OLD + '\n' + labels.PROBE + '\n' + labels.PROBE).encode()
        with self.assertRaises(SystemExit):
            labels.edit(data)
        with patch.object(labels, 'SHA', hashlib.sha256(data).hexdigest()), self.assertRaises(SystemExit):
            labels.edit(data)
