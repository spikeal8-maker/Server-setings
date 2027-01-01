import hashlib
import importlib.util
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("school_menu", SCRIPTS / "install-school-1panel-operator-shortcuts.py")
menu = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(menu)


class OperatorMenuTests(unittest.TestCase):
    def test_migration_ignores_a_modified_old_shortcut(self):
        group, name = "Former managed group", "Former command"
        body = menu.school("original")
        owned = {"groupID": 2, "command": body}
        groups = {"Default": {"id": 1, "isDefault": True}, group: {"id": 2, "isDefault": False}}
        fingerprint = hashlib.sha256((name + "\0" + body).encode()).hexdigest()
        with patch.object(menu, "OLD_GROUPS", {group: (fingerprint,)}):
            self.assertEqual(menu.old_commands(groups, {name: owned}, {}), {name: owned})
            self.assertEqual(menu.old_commands(groups, {name: {**owned, "command": menu.school("custom")}}, {}), {})

    def test_existing_update_button_has_a_read_only_migration_plan(self):
        group = "ASA Lab · Обновление"
        name = "Установить обновление"
        groups = {"Default": {"id": 1, "isDefault": True}, group: {"id": 2, "isDefault": False}}
        commands = {name: {"groupID": 2, "command": menu.school(menu.PREVIOUS_COMMANDS[name])}}
        api = Mock()
        with patch.object(menu, "snapshot", return_value=(groups, commands)), patch("builtins.print") as report:
            menu.reconcile(api, {}, apply=False)
            self.assertIn("commands_to_update=1", report.call_args.args[0])
            commands[name]["command"] = menu.school(f"{menu.ASA} update")
            menu.reconcile(api, {}, apply=False)
            self.assertIn("commands_to_update=1", report.call_args.args[0])
            api.request.assert_not_called()
            commands[name]["command"] = "custom command"
            with self.assertRaisesRegex(SystemExit, "уже отличается"):
                menu.reconcile(api, {}, apply=False)

    def test_update_buttons_store_short_commands_for_the_school_host(self):
        self.assertEqual(dict(menu.MENU[menu.UPDATE_GROUP]), {
            "Проверить обновления": "sudo asa-school check",
            "Установить обновление": "sudo asa-school update",
        })

    @unittest.skipUnless(os.name == "posix", "Tests the Ubuntu shell launcher")
    def test_school_launcher_refuses_to_update_another_1panel_terminal_host(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            hostname = root / "hostname"
            engine = root / "engine"
            hostname.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_HOST"\n')
            engine.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            for path in (hostname, engine):
                path.chmod(0o755)
            wrapper = root / "asa-school"
            wrapper.write_text(menu.SCHOOL_LAUNCHER_SOURCE.read_text()
                               .replace("/usr/bin/hostname", str(hostname))
                               .replace("/usr/bin/systemd-run", "/bin/false")
                               .replace("/usr/local/bin/asa", str(engine)))
            for host, expected in (("asa-school-01", 0), ("admins-MS-7D22", 2)):
                with self.subTest(host=host):
                    result = subprocess.run(["sh", str(wrapper), "check"], env={**os.environ, "TEST_HOST": host},
                                            capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, expected)
                    self.assertEqual(result.stdout, "check\n" if expected == 0 else "")

    def test_h03_shortcut_plan_does_not_archive_an_existing_school_group(self):
        group, name = menu.UPDATE_GROUP, menu.RETIRED_RETURN
        groups = {"Default": {"id": 1, "isDefault": True}, group: {"id": 2, "isDefault": False}}
        prior = {name: {"groupID": 2, "command": menu.school(f"{menu.ASA} rollback-plan")}}
        h03 = {group: tuple((label, "sudo asa-test " + action) for label, action in menu.UPDATE_ACTIONS.items())}
        api = Mock()
        with patch.object(menu, "snapshot", return_value=(groups, prior)), patch("builtins.print") as report:
            menu.reconcile(api, {}, apply=False, menu=h03)
            self.assertIn("commands_to_add=2 old_commands_to_remove=0", report.call_args.args[0])
            api.request.assert_not_called()

    def test_only_managed_return_button_is_archived(self):
        group, name = menu.UPDATE_GROUP, menu.RETIRED_RETURN
        groups = {"Default": {"id": 1, "isDefault": True}, group: {"id": 2, "isDefault": False}}
        row = {"groupID": 2, "command": menu.school(f"{menu.ASA} rollback-plan")}
        self.assertEqual(menu.old_commands(groups, {name: row}, {}), {name: row})
        self.assertEqual(menu.old_commands(groups, {name: {**row, "command": "custom"}}, {}), {})

    def test_legacy_launcher_is_rejected_before_it_can_run(self):
        with patch.object(menu.LAUNCHER.__class__, "lstat", return_value=Mock(st_mode=0o120777, st_uid=0)), \
                patch.object(menu.subprocess, "run") as run:
            with self.assertRaisesRegex(SystemExit, "постоянную команду"):
                menu.require_canonical_updater()
            run.assert_not_called()

    def test_old_protected_launcher_cannot_silently_pass_the_new_contract(self):
        path_type = menu.LAUNCHER.__class__
        settings = '{"profile":"production","project":"asa-lab-school",' \
                   '"updatePolicy":{"receipt":"/var/backups/asa-school-gfs/receipts/latest-full.json"}}'
        with patch.object(path_type, "lstat", return_value=Mock(st_mode=0o100755, st_uid=0)), \
                patch.object(path_type, "read_text", return_value=settings), \
                patch.object(menu.subprocess, "run", return_value=Mock(stdout="ASA_LAUNCHER_OFFSITE_V1\n")) as run:
            with self.assertRaisesRegex(SystemExit, "постоянную команду"):
                menu.require_canonical_updater()
            self.assertEqual(run.call_args.args[0][-1], "/srv/asa-lab")


@unittest.skipUnless(os.name == "posix", "Ubuntu shell and filesystem")
class PanelCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.ui = menu.SCHOOL_LAUNCHER
        self.backend = menu.PANEL_BACKEND
        self.body = menu.SCHOOL_LAUNCHER_SOURCE.read_bytes()
        self.files = {self.ui: b"test panel", self.backend: self.body}
        self.metadata = {p: Mock(st_mode=0o040755, st_uid=0, st_gid=0)
                         for path in self.files for p in path.parents}
        self.metadata.update({p: Mock(st_mode=0o100755, st_uid=0, st_gid=0) for p in self.files})

        def metadata(path):
            if path not in self.metadata:
                raise FileNotFoundError(str(path))
            return self.metadata[path]

        def read(path):
            return self.body if path == menu.SCHOOL_LAUNCHER_SOURCE else self.files[path]

        self.assertEqual(self.backend, Path("/usr/local/libexec/asa-panel/asa-school"))
        self.assertEqual(menu.PANEL_SHA256, "b2017fa134622abf9cf4287cf5c3b632250c9b099e451320f290a05bf5348158")
        self.assertEqual(menu.PANEL_TITLES_SHA256, "a6b9f6ac2df4439630209ad73e8369551b42ea2cb506c53824daadd6c552910a")
        self.assertNotEqual(menu.PANEL_SHA256, menu.PANEL_TITLES_SHA256)
        self.assertEqual(hashlib.sha256(self.body).hexdigest(), menu.PANEL_BACKEND_SHA256)
        self.titles = b"test panel with release titles"
        for stub in (patch.object(Path, "lstat", metadata), patch.object(Path, "read_bytes", read),
                     patch.object(menu, "PANEL_TITLES_SHA256", hashlib.sha256(self.titles).hexdigest()),
                     patch.object(menu, "PANEL_SHA256", hashlib.sha256(self.files[self.ui]).hexdigest())):
            stub.start()
            self.addCleanup(stub.stop)

    def test_exact_pair_is_kept_and_verified(self):
        with patch.object(menu, "verify_short_launcher") as verify, \
                patch.object(menu.tempfile, "NamedTemporaryFile", side_effect=AssertionError):
            self.assertEqual(menu.launcher_plan(self.body), "unchanged")
            verify.assert_not_called()
            menu.install_school_launcher()
            verify.assert_called_once_with("asa-school")

    def test_other_versions_missing_backend_or_unsafe_files_are_rejected(self):
        for path in self.files:
            with self.subTest(path=path), patch.dict(self.files, {path: self.files[path] + b"\n"}):
                with self.assertRaises(SystemExit):
                    menu.launcher_plan(self.body)
            for change in (dict(st_uid=1), dict(st_gid=1), dict(st_mode=0o100775), dict(st_mode=0o120755)):
                with self.subTest(path=path, change=change), patch.multiple(self.metadata[path], **change):
                    with self.assertRaises(SystemExit):
                        menu.launcher_plan(self.body)
        del self.metadata[self.backend]
        with self.assertRaises(SystemExit):
            menu.launcher_plan(self.body)

    def test_verify_each_ancestor_of_both_commands(self):
        for path in self.metadata.keys() - self.files.keys():
            for change in (dict(st_uid=1), dict(st_mode=0o040775), dict(st_mode=0o040757), dict(st_mode=0o120755)):
                with self.subTest(path=path, change=change), patch.multiple(self.metadata[path], **change):
                    with self.assertRaisesRegex(SystemExit, "Небезопасный каталог"):
                        menu.launcher_plan(self.body)


class TitlesPanelCompatibilityTests(PanelCompatibilityTests):
    """Run the exact same acceptance and rejection cases for the new UI."""
    def setUp(self):
        super().setUp()
        self.files[self.ui] = self.titles


@unittest.skipUnless(os.name == "posix", "Ubuntu shell and filesystem")
class DetachedUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = root = Path(temporary.name)
        self.log = root / "current.log"
        self.wrapper = root / "asa-school"
        self.engine = root / "engine"
        self.unit = "asa-school-test-" + root.name + ".service"
        self.runner = root / "runner"
        self.runner.write_text("""#!/bin/sh
set -eu
printf '%s\n' "$@" > "$TEST_ROOT/args"
while [ "$1" != /bin/sh ]; do shift; done
exec "$@"
""")
        self.runner.chmod(0o755)
        self.engine.write_text('#!/bin/sh\necho "manager $*"\nexit 17\n')
        self.engine.chmod(0o755)
        self.script = (menu.SCHOOL_LAUNCHER_SOURCE.read_text()
                       .replace("/usr/bin/hostname", 'printf "%s" "$TEST_HOST"')
                       .replace("/usr/local/bin/asa", str(self.engine))
                       .replace("/var/log/asa-school-update/current.log", str(self.log))
                       .replace("asa-school-update.service", self.unit))
        self.wrapper.write_text(self.script.replace("/usr/bin/systemd-run", str(self.runner))
                                .replace("/usr/bin/systemctl", "/bin/true"))

    def invoke(self, *args, host="asa-school-01"):
        return subprocess.run(["sh", str(self.wrapper), *args], timeout=6, capture_output=True,
                              text=True, env={**os.environ, "TEST_HOST": host, "TEST_ROOT": str(self.root)})

    def test_wrong_host_or_bad_arguments_never_submit(self):
        for result in (self.invoke("update", host="asa-school-test-01"), self.invoke("update", "--root", "/tmp"),
                       self.invoke("update", "--deployment-digest", "sha256:nonsense")):
            self.assertEqual(result.returncode, 2)
        self.assertFalse((self.root / "args").exists())
        self.assertFalse(self.log.exists())

    def test_verified_launcher_and_check_still_forward_directly(self):
        for args in (("check", "--verbose"), ("--launcher-verify", "/srv/asa-lab")):
            result = self.invoke(*args)
            self.assertEqual(result.returncode, 17)
            self.assertEqual(result.stdout.strip(), "manager " + " ".join(args))
        self.assertFalse((self.root / "args").exists())

    def test_detached_job_has_a_private_log_and_preserves_failure(self):
        self.log.write_text("earlier")
        self.assertIn("earlier", self.invoke("status").stdout)
        self.assertFalse((self.root / "args").exists())
        self.assertEqual(self.invoke("update", "--verbose").returncode, 2)
        arguments = (self.root / "args").read_text().splitlines()
        self.assertIn("--unit=" + self.unit, arguments)
        for flag in ("--collect", "--service-type=exec", "--expand-environment=no",
                     "--property=LogsDirectoryMode=0700", "--property=StandardInput=null", "--property=Restart=no"):
            self.assertIn(flag, arguments)
        for flag in ("--pipe", "--wait", "--pty", "--scope"):
            self.assertNotIn(flag, arguments)
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        status = self.invoke("status").stdout
        self.assertIn("manager update --verbose", status)
        self.assertIn("ASA_UPDATE_END exit=17", status)
        self.assertEqual((self.root / "current.log.previous").read_text(), "earlier")

    def test_bus_failure_never_falls_back_to_foreground(self):
        self.runner.write_text("#!/bin/sh\nexit 1\n")
        result = self.invoke("update")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("manager", result.stdout)
        self.assertIn("asa-school status", result.stderr)
        self.assertFalse(self.log.exists())

    def test_upgrade_allows_only_the_exact_old_root_owned_command(self):
        old = '''#!/bin/sh
set -eu
if [ "$(/usr/bin/hostname)" != asa-school-01 ]; then
  printf '%s\\n' 'Откройте терминал школьного сервера.' >&2
  exit 2
fi
case "${1:-}" in
  check|update|--launcher-verify) exec /usr/local/bin/asa "$@" ;;
  *) printf '%s\\n' 'Используйте sudo asa-school check или sudo asa-school update.' >&2; exit 2 ;;
esac
'''
        self.wrapper.write_text(old)
        metadata = Mock(st_mode=0o100755, st_uid=0, st_gid=0)
        folder = Mock(st_mode=0o040755, st_uid=0, st_gid=0)
        with patch.object(menu, "SCHOOL_LAUNCHER", self.wrapper), \
                patch.object(Path, "lstat", lambda path: metadata if path == self.wrapper else folder), \
                patch.object(menu, "verify_short_launcher") as verify:
            metadata.st_uid = 1000
            with self.assertRaises(SystemExit):
                menu.install_school_launcher()
            metadata.st_uid = 0
            verify.side_effect = SystemExit("verify failed")
            with self.assertRaisesRegex(SystemExit, "verify failed"):
                menu.install_school_launcher()
            self.assertEqual(self.wrapper.read_text(), old)
            verify.reset_mock(side_effect=True)
            menu.install_school_launcher()
            self.assertEqual(self.wrapper.read_bytes(), menu.SCHOOL_LAUNCHER_SOURCE.read_bytes())
            inode = self.wrapper.stat().st_ino
            menu.install_school_launcher()
            self.assertEqual(inode, self.wrapper.stat().st_ino)
            self.assertEqual(verify.call_count, 2)
            self.wrapper.write_text(old + "# local changes")
            with self.assertRaises(SystemExit):
                menu.install_school_launcher()
            self.assertEqual(self.wrapper.read_text(), old + "# local changes")

    @unittest.skipUnless(os.getenv("ASA_TEST_USER_SYSTEMD") == "1", "Requires local systemd --user")
    def test_real_user_service_outlives_submitter_and_refuses_duplicate(self):
        # Isolated user unit, a fake manager and temp files. Never use the system bus.
        self.wrapper.write_text(self.script.replace("/usr/bin/systemd-run", "/usr/bin/systemd-run --user")
                                .replace("/usr/bin/systemctl", "/usr/bin/systemctl --user")
                                .replace("--property=LogsDirectory=asa-school-update", "")
                                .replace("=/root", "=" + str(self.root)))
        self.engine.write_text('#!/bin/sh\necho "started"\nsleep 2\necho "finished"\n')
        first = self.invoke("update")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn(self.unit, self.invoke("status").stdout)
        self.assertEqual(self.invoke("update").returncode, 2)
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if self.log.exists() and "ASA_UPDATE_END" in self.log.read_text():
                break
            time.sleep(0.1)
        job_id = first.stdout.split("ASA_UPDATE_END exit=0 ")[1].strip().rstrip(".")
        self.assertEqual(len(job_id), 36)
        self.assertIn("finished\nASA_UPDATE_END exit=0 " + job_id, self.invoke("status").stdout)
        self.assertEqual(self.log.read_text().count("started"), 1)


if __name__ == "__main__":
    unittest.main()
