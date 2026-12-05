"""Standalone H04 runtime, 1Panel transport and reversible cutover contracts."""
import contextlib
import http.client
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / 'scripts'))
from asa_ops import admin_executor, ai_profile, host_profile, official_http, server
from asa_ops.store import OpsError, Store

spec = importlib.util.spec_from_file_location('ai_install', SOURCE / 'scripts/install-ai-host-admin.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def catalog(names):
    return {'tools': [{'name': name, 'inputSchema': {'type': 'object'}} for name in sorted(names)]}


class StandaloneProfile(unittest.TestCase):
    def test_rejects_non_host_admin_mode(self):
        with self.assertRaisesRegex(OpsError, 'OPERATIONS_MODE'):
            host_profile.standalone({'identity_kind': 'standalone-host', 'operations_mode': 'lifecycle'})

    def test_runtime_uses_existing_http_mcp_and_blocks_unexpected_tools(self):
        controller = server.Controller.__new__(server.Controller)
        controller.config = {'identity_kind': 'standalone-host', 'operations_mode': 'host-admin-only',
                             'hostname': 'asa-ai-server', 'host_admin_enabled': True,
                             'installation': {'id': 'asa-ai-server'}}
        base_catalog = catalog(official_http.OFFICIAL_TOOLS)
        controller.official = Mock()
        controller.official.request.return_value = base_catalog
        actual = controller.rpc({'method': 'tools/list'})
        self.assertEqual(actual['tools'][:11], base_catalog['tools'])
        self.assertEqual({tool['name'] for tool in actual['tools'][11:]}, host_profile.HOST_TOOLS)
        controller.official.request.return_value = catalog(official_http.OFFICIAL_TOOLS | {'unknown'})
        with self.assertRaisesRegex(OpsError, 'Unexpected MCP tool'):
            controller.rpc({'method': 'tools/list'})
        controller.official.request.reset_mock()
        with self.assertRaisesRegex(OpsError, 'Unknown tool'):
            controller.rpc({'method': 'tools/call', 'params': {'name': 'unknown'}})
        controller.official.request.assert_not_called()
        response = controller.rpc({'method': 'tools/call', 'params': {'name': 'asa_cloud_transfer'}})
        self.assertEqual(response['structuredContent']['error']['code'], 'CAPABILITY_DISABLED')
        args = {'name': 'list_databases', 'arguments': {'name': 'sample'}}
        controller.rpc({'method': 'tools/call', 'params': args})
        controller.official.request.assert_called_once_with('tools/call', args)

    def test_durable_key_reuses_operation_without_second_launch(self):
        with tempfile.TemporaryDirectory() as temp:
            controller = server.Controller.__new__(server.Controller)
            controller.config = {'identity_kind': 'standalone-host', 'operations_mode': 'host-admin-only',
                                 'hostname': 'asa-ai-server', 'host_admin_enabled': True,
                                 'installation': {'id': 'asa-ai-server', 'root': temp}}
            controller.store = Store(temp)
            controller.lock = threading.Lock()
            controller.launch = Mock(side_effect=lambda record, _: record)
            args = {'installation_id': 'asa-ai-server', 'command': 'hostname',
                    'idempotency_key': 'ai-test-hostname-key'}
            with patch.object(host_profile, 'executor_identity', return_value='a' * 32):
                first = controller.dispatch('asa_admin_execute', args)
                replay = controller.dispatch('asa_admin_execute', args)
                with self.assertRaises(OpsError) as conflict:
                    controller.dispatch('asa_admin_execute', dict(args, command='id'))
                with self.assertRaises(OpsError):
                    controller.dispatch('asa_admin_execute', dict(args, installation_id='another-host'))
            self.assertEqual(conflict.exception.code, 'IDEMPOTENCY_CONFLICT')
            self.assertFalse(first['reused'])
            self.assertTrue(replay['reused'])
            self.assertEqual(first['operation']['operation_id'], replay['operation']['operation_id'])
            controller.launch.assert_called_once()

    @unittest.skipUnless(os.geteuid() == 0, 'Root-owned standalone identity integration')
    def test_root_rechecks_peer_hostname_id_generation_and_machine(self):
        with tempfile.TemporaryDirectory(dir='/var/lib') as temp:
            host = socket.gethostname()
            config = {'enabled': True, 'root': temp, 'operations_mode': 'host-admin-only',
                      'hostname': host, 'owner_uid': 1234, 'installation_id': 'asa-ai-server',
                      'identity_kind': 'standalone-host', 'installation_instance_id': 'a' * 32}
            identity = {'format': 'standalone-host', 'hostname': host, 'installation_id': 'asa-ai-server',
                        'instanceId': 'a' * 32, 'machine_id_sha256': admin_executor.machine_id_hash()}
            path = Path(temp) / admin_executor.HOST_IDENTITY_FILE
            installer.create(path, json.dumps(identity))
            request = {'action': 'execute', 'installation_id': 'asa-ai-server', 'installation_instance_id': 'a' * 32}
            admin_executor.authorize(config, request, 1234)
            for changes, payload, uid, failure in (
                ({'hostname': 'wrong-host'}, request, 1234, 'ADMIN_HOST'),
                ({}, dict(request, installation_id='wrong-id'), 1234, 'ADMIN_INSTALLATION'),
                ({}, request, 1235, 'ADMIN_PEER'),
                ({}, dict(request, installation_instance_id='b' * 32), 1234, 'STALE_INSTALLATION'),
            ):
                with self.subTest(failure=failure), self.assertRaisesRegex(ValueError, failure):
                    admin_executor.authorize(dict(config, **changes), payload, uid)
            path.write_text(json.dumps(dict(identity, machine_id_sha256='b' * 64)))
            with self.assertRaisesRegex(ValueError, 'ADMIN_HOST_INSTALLATION'):
                admin_executor.authorize(config, request, 1234)
            path.write_text(json.dumps(identity))
            path.chmod(0o640)
            with self.assertRaisesRegex(ValueError, 'ADMIN_STORAGE_IDENTITY'):
                admin_executor.authorize(config, request, 1234)


class OfficialTransport(unittest.TestCase):
    def test_session_sse_json_bearer_and_no_write_retry(self):
        events = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                msg = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                method = msg['method']
                events.append((method, self.headers['Authorization'], self.headers.get('Mcp-Session-Id')))
                if method == 'notifications/initialized':
                    self.send_response(202)
                    self.end_headers()
                    return
                result = {'jsonrpc': '2.0', 'id': msg['id']}
                if method == 'initialize':
                    result['result'] = {'protocolVersion': '2025-03-26'}
                elif method == 'tools/list':
                    result['result'] = catalog(official_http.OFFICIAL_TOOLS)
                else:
                    self.send_error(503)
                    return
                self.send_response(200)
                if method == 'initialize':
                    self.send_header('Mcp-Session-Id', 'fixture-session')
                    self.send_header('Content-Type', 'application/json')
                    data = json.dumps(result).encode()
                else:
                    self.send_header('Content-Type', 'text/event-stream')
                    data = b'event: message\n' + b'data: ' + json.dumps(result).encode() + b'\n\n'
                self.end_headers()
                self.wfile.write(data)

            def do_DELETE(self):
                events.append(('delete', self.headers['Authorization'], self.headers.get('Mcp-Session-Id')))
                self.send_response(204)
                self.end_headers()

        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler) as fixture:
            worker = threading.Thread(target=fixture.serve_forever, daemon=True)
            worker.start()
            connect = http.client.HTTPConnection
            client = official_http.OfficialHTTP('a' * 64)
            try:
                with patch.object(http.client, 'HTTPConnection', side_effect=lambda host, port, timeout:
                                  connect(host, fixture.server_port, timeout=timeout)):
                    actual = client.request('tools/list', {})
                    self.assertEqual(actual, catalog(official_http.OFFICIAL_TOOLS))
                    with self.assertRaises(OpsError):
                        client.request('tools/call', {'name': 'create_website'})
            finally:
                fixture.shutdown()
                worker.join()
        self.assertEqual([method for method, _, _ in events],
                         ['initialize', 'notifications/initialized', 'tools/list', 'delete',
                          'initialize', 'notifications/initialized', 'tools/call', 'delete'])
        for method, bearer, session in events:
            self.assertEqual(bearer, 'Bearer ' + 'a' * 64)
            self.assertEqual(session, None if method == 'initialize' else 'fixture-session')

    def test_adapter_rejects_missing_invalid_and_browser_origin_before_dispatch(self):
        controller = Mock()
        controller.config = {'port': 0}
        controller.rpc.return_value = {'ok': True}
        constructor = http.server.ThreadingHTTPServer
        listening = threading.Event()
        instances = []

        def listen(address, handler):
            fixture = constructor(address, handler)
            instances.append(fixture)
            listening.set()
            return fixture

        with patch.object(server, 'Controller', return_value=controller), \
                patch.object(http.server, 'ThreadingHTTPServer', side_effect=listen), \
                patch.dict(os.environ, {'ASA_OPS_TOKEN': 'a' * 64}):
            worker = threading.Thread(target=server.serve, args=('unused-config.json',), daemon=True)
            worker.start()
            self.assertTrue(listening.wait(5))
            with instances[0] as fixture:
                try:
                    for credential, origin, want in (
                        (None, None, 401), ('invalid', None, 401),
                        ('a' * 64, 'https://example.com', 403), ('a' * 64, None, 200),
                    ):
                        headers = {'Content-Type': 'application/json'}
                        if credential:
                            headers['Authorization'] = 'Bearer ' + credential
                        if origin:
                            headers['Origin'] = origin
                        connection = http.client.HTTPConnection('127.0.0.1', fixture.server_port, timeout=5)
                        try:
                            connection.request('POST', '/mcp', '{"jsonrpc":"2.0","id":1,"method":"ping"}', headers)
                            with connection.getresponse() as response:
                                self.assertEqual(response.status, want)
                        finally:
                            connection.close()
                finally:
                    fixture.shutdown()
                    worker.join()
        controller.rpc.assert_called_once_with({'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})


class InstallGuards(unittest.TestCase):
    def test_plan_and_exact_host_guard(self):
        with patch.object(installer.socket, 'gethostname', return_value='not-ai-server'):
            with contextlib.redirect_stdout(io.StringIO()) as output, patch.object(installer, 'preflight') as probe:
                self.assertEqual(installer.main([]), 0)
                self.assertEqual(json.loads(output.getvalue())['live_preflight'], 'not_run')
                probe.assert_not_called()
            with contextlib.redirect_stderr(io.StringIO()) as output:
                self.assertEqual(installer.main(['--apply', '--enable-full-admin', '--source-sha', 'a' * 40,
                                                 '--expected-host', 'asa-ai-server']), 2)
                self.assertEqual(json.loads(output.getvalue())['code'], 'EXACT_ROOT_HOST_REQUIRED')

    def test_unexpected_effective_command_blocks_baseline(self):
        fixture = (f'FragmentPath={ai_profile.GATEWAY_UNIT}\nDropInPaths=\n'
                   f'EnvironmentFiles={ai_profile.GATEWAY_ENV} (ignore_errors=no)\n'
                   f'ExecStart={{ path=/bin/proxy ; argv[]={ai_profile.GATEWAY_COMMAND}'
                   'http://127.0.0.1:39443/mcp ; }}')
        with patch.object(installer, 'trusted_metadata'), patch.object(installer, 'run', return_value=fixture):
            with self.assertRaisesRegex(OpsError, 'GATEWAY_EFFECTIVE_ROUTE_DRIFT'):
                installer.gateway_route(39443)

    def test_preflight_checks_template_via_valid_instance_name(self):
        with patch.multiple(installer, trusted_metadata=Mock(), no_workers=Mock(),
                            baseline=Mock(return_value='fixture'), listeners=Mock(return_value=[]),
                            container_state=Mock(return_value=[]), machine_id_hash=Mock(),
                            run=Mock(return_value='not-found\n')), \
                patch.object(installer.os.path, 'lexists', return_value=False), \
                patch.object(installer.shutil, 'which', return_value='/bin/fixture'):
            self.assertEqual(installer.preflight(), ('fixture', []))
            names = [call.args[0][2] for call in installer.run.call_args_list]
            self.assertEqual(names, ['asa-operations.service', 'asa-admin-executor.socket',
                                     'asa-admin-executor@preflight.service'])

    @unittest.skipUnless(os.geteuid() == 0, 'Root-owned rollback integration')
    def test_failing_public_proof_restores_original_route_and_env(self):
        with tempfile.TemporaryDirectory(dir='/var/lib') as directory:
            root = Path(directory)
            unit, env, mcp = (root / name for name in ('gateway.service', 'gateway.env', 'mcp.env'))
            dropin = root / 'gateway.service.d/20-ai-host-admin.conf'
            receipt = root / 'receipt.json'
            before = 'PASSWORD=fixture-private\nPROXY_BEARER_TOKEN=legacy\nOTHER=preserved\n'
            installer.create(unit, 'fixture unit\n')
            installer.create(env, before)
            installer.create(mcp, 'MCP_ACCESS_LEVEL=full\n')
            installer.create(receipt, json.dumps({'source_sha': 'a' * 40,
                             'installation_id': 'asa-ai-server', 'before_containers': []}))
            with patch.multiple(ai_profile, GATEWAY_UNIT=unit, GATEWAY_ENV=env), \
                    patch.multiple(installer, RECEIPT=receipt, MCP_ENV=mcp, DROPIN=dropin, ROLLBACK=root / 'backup'), \
                    patch.object(installer, 'no_workers'), patch.object(installer, 'gateway_route'), \
                    patch.object(installer, 'baseline'), patch.object(installer, 'private_acceptance', return_value='new'), \
                    patch.object(installer, 'container_state', return_value=[]), \
                    patch.object(installer, 'restart_gateway') as restart, \
                    patch.object(installer, 'public_proof', side_effect=[
                        {'status': 'PASS'}, OpsError('PROOF', 'failed'), {'status': 'PASS'}, {'status': 'PASS'},
                    ]):
                with self.assertRaisesRegex(OpsError, 'failed'):
                    installer.switch_gateway('a' * 40)
                self.assertEqual(restart.call_count, 2)
                self.assertEqual(env.read_text(), before)
                self.assertFalse(dropin.exists())
                switched = installer.switch_gateway('a' * 40)
                self.assertEqual(switched['status'], 'PASS')
                self.assertEqual(restart.call_count, 3)
                self.assertIn('PROXY_BEARER_TOKEN=new', env.read_text())
                self.assertTrue(dropin.exists())
                self.assertEqual((root / 'backup/gateway.env.before').read_text(), before)


if __name__ == '__main__':
    unittest.main()
