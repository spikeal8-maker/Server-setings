import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/vm101/repair_pg_health.py'
spec = importlib.util.spec_from_file_location('vm101_health', SCRIPT)
pg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pg)


class VM101Health(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'updater').mkdir()
        self.patched('ROOT', self.root)
        self.patched('BACKUPS', self.root)
        disk = patch.object(pg.shutil, 'disk_usage', return_value=Mock(free=20 * 1024**3))
        disk.start()
        self.addCleanup(disk.stop)
        self.mock_read = self.patched('readiness', Mock(return_value=('abc', 396)))
        self.command = self.patched('call', Mock(side_effect=self.fake_call))
        self.live = {
            'Image': 'test-image', 'Id': 'original-id',
            'HostConfig': {}, 'Config': {
                'Labels': {'com.docker.compose.project': 'asa101-h03',
                           'com.docker.compose.service': 'postgres'},
                'Env': ['POSTGRES_DB=' + pg.DATABASE],
                'Healthcheck': {'Test': ['CMD-SHELL', pg.OLD], 'Timeout': 3000000000}},
            'Mounts': [{'Destination': '/var/lib/postgresql/data', 'Name': pg.VOLUME}],
            'State': {'Health': {'Status': 'healthy'}}}
        service = {'image': 'postgres:17.7-bookworm', 'environment': {'POSTGRES_DB': pg.DATABASE},
                   'volumes': ['pgdata:/var/lib/postgresql/data'],
                   'healthcheck': {'test': ['CMD-SHELL', pg.OLD.replace('$', '$$')], 'timeout': '3s'}}
        self.original = [json.dumps({'services': {'postgres': service}}),
                         json.dumps({'postgres': {'check': self.live['Config']['Healthcheck'],
                                                  'digest': 'test-image'}})]
        for name, value in zip(pg.FILES, self.original):
            (self.root / name).write_text(value)
        self.starts = 0
        self.resolved = {
            'volumes': {'pgdata': {'name': pg.VOLUME}},
            'services': {'postgres': {'image': 'postgres:17.7-bookworm', 'volumes': [
                {'type': 'volume', 'source': 'pgdata', 'target': '/var/lib/postgresql/data',
                 'volume': {}}]}}}

    def patched(self, name, value):
        p = patch.object(pg, name, value)
        self.addCleanup(p.stop)
        return p.start()

    def fake_call(self, *args, **kwargs):
        if args[:2] == ('docker', 'inspect'):
            return json.dumps([self.live])
        if args[:2] == ('docker', 'image'):
            return 'test-image'
        if args[:2] == ('systemctl', 'show'):
            return 'inactive'
        if args[:2] == ('systemctl', 'start'):
            (self.root / '20270101T090000Z').mkdir()
            return ''
        if args[0] == 'sha256sum':
            return 'pg.age: OK\nminio.age: OK\nsettings.age: OK'
        if args[:2] == ('docker', 'exec'):
            return 'docker-init'
        if args[:len(pg.DC)] == pg.DC:
            if 'config' in args:
                return json.dumps(self.resolved)
            self.assertEqual(args[-1], 'postgres')
            self.assertIn('--no-deps', args)
            self.assertIn('never', args)
            self.starts += 1
            new = json.loads((self.root / pg.FILES[0]).read_text())['services']['postgres']
            self.live['HostConfig']['Init'] = new.get('init')
            self.live['Config']['Healthcheck'] = json.loads(
                (self.root / pg.FILES[1]).read_text())['postgres']['check']
            return ''
        self.fail(args)

    def unchanged(self):
        self.assertEqual([(self.root / name).read_text() for name in pg.FILES], self.original)

    def test_plan_never_starts_backup_or_recreates_postgres(self):
        pg.repair(False)
        self.unchanged()
        self.assertEqual(self.starts, 0)
        self.assertEqual(len(list(self.root.iterdir())), 3)

    def test_apply_and_repeat(self):
        pg.repair(True)
        self.assertTrue(self.live['HostConfig']['Init'])
        self.assertEqual(self.live['Config']['Healthcheck']['Timeout'], 10_000_000_000)
        self.assertEqual(self.live['Config']['Healthcheck']['Test'],
                         ['CMD-SHELL', 'exec pg_isready -t 2 -U "$POSTGRES_USER" -d postgres'])
        pg.repair(True)
        self.assertEqual(self.starts, 1)
        self.assertEqual(len(list(self.root.glob('updater/pg-health-*'))), 1)

    def test_safe_failure_on_unknown_state(self):
        original = copy.deepcopy(self.live)
        for key, value in [('Mounts', []), ('HostConfig', {'Init': True}),
                           ('Image', 'wrong'), ('State', {'Health': {'Status': 'unhealthy'}})]:
            self.live = copy.deepcopy(original)
            self.live[key] = value
            with self.assertRaises(RuntimeError):
                pg.repair(True)
            self.unchanged()
            self.assertEqual(self.starts, 0)

    def test_resolved_drift_rejected_before_backup(self):
        baseline = copy.deepcopy(self.resolved)
        for field, value in [('image', 'postgres:latest'), ('source', 'other'),
                             ('type', 'bind'), ('target', '/wrong'), ('read_only', True),
                             ('volume', {'subpath': 'other'})]:
            with self.subTest(field=field):
                self.resolved = copy.deepcopy(baseline)
                service = self.resolved['services']['postgres']
                target = service if field == 'image' else service['volumes'][0]
                target[field] = value
                with self.assertRaisesRegex(RuntimeError, 'Resolved .* mismatch'):
                    pg.repair(True)
                self.unchanged()
                self.assertEqual(self.starts, 0)
                self.assertEqual(len(list(self.root.iterdir())), 3)

    def test_missing_backup_stops_before_writes(self):
        self.command.side_effect = lambda *a, **kw: (
            '' if a[:2] == ('systemctl', 'start') else self.fake_call(*a, **kw))
        with self.assertRaisesRegex(RuntimeError, 'one new backup'):
            pg.repair(True)
        self.unchanged()
        self.assertEqual(self.starts, 0)

    def test_readiness_failure_rolls_back_both_files_and_rechecks(self):
        with patch.object(pg, 'wait_ready', side_effect=[RuntimeError('timeout'), None]) as wait:
            with self.assertRaisesRegex(RuntimeError, 'timeout'):
                pg.repair(True)
        self.assertEqual(wait.call_count, 2)
        self.assertEqual(self.starts, 2)
        self.unchanged()
        self.assertFalse(self.live['HostConfig']['Init'])

    def test_unchanged_files_on_concurrent_release_change(self):
        self.mock_read.side_effect = [('abc', 396), ('def', 398)]
        with self.assertRaisesRegex(RuntimeError, 'Changed during backup'):
            pg.repair(True)
        self.unchanged()
        self.assertEqual(self.starts, 0)


if __name__ == '__main__':
    unittest.main()
