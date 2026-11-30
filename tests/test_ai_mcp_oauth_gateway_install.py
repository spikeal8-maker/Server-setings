import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

P = Path(__file__).resolve().parents[1] / "scripts/install-ai-mcp-oauth-gateway.py"
spec = importlib.util.spec_from_file_location("ai_mcp_oauth", P)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

class AIGatewayTests(unittest.TestCase):
    def setUp(self):
        mod.HOST = "ai-test-host"
        mod.DOMAIN = "ai.example.org"

    def test_wrong_host_stops_before_file_access(self):
        with patch.object(mod.os, "geteuid", return_value=0), patch.object(mod.socket, "gethostname", return_value="other"):
            with self.assertRaisesRegex(mod.GateError, "WRONG_HOST"):
                mod.require_state()

    def test_backend_requires_only_loopback(self):
        with patch.object(mod, "listeners", return_value=["0.0.0.0:39443"]):
            with self.assertRaisesRegex(mod.GateError, "BACKEND_NOT_LOOPBACK_ONLY"):
                mod.check_backend()

    def test_backend_requires_auth(self):
        with patch.object(mod, "listeners", return_value=["127.0.0.1:39443"]), patch.object(mod, "local_get", return_value=(200, "", b"")):
            with self.assertRaisesRegex(mod.GateError, "BACKEND_MISSING_AUTH_NOT_401"):
                mod.check_backend()

    def responses(self, resource="https://ai.example.org/mcp", denied=401):
        return [(200,"",json.dumps({"resource":resource}).encode()),
                (200,"",b'{"issuer":"https://ai.example.org/"}'),
                (401,'Bearer resource_metadata="https://ai.example.org/.well-known/oauth-protected-resource/mcp"',b""),
                (denied,'Bearer resource_metadata="https://ai.example.org/.well-known/oauth-protected-resource/mcp"',b"")]

    def test_metadata_and_denial(self):
        with patch.object(mod, "listeners", return_value=["127.0.0.1:39450"]), patch.object(mod, "local_get", side_effect=self.responses()) as call:
            mod.check_local_gateway()
            self.assertEqual(call.call_args_list[-1].args[2], {"Authorization":"Bearer invalid"})

    def test_wrong_resource(self):
        with patch.object(mod, "local_get", side_effect=self.responses("https://ai.example.org/")):
            with self.assertRaisesRegex(mod.GateError, "OAUTH_METADATA_RESOURCE_MISMATCH"):
                mod.check_local_gateway()

    def test_invalid_bearer_not_allowed(self):
        with patch.object(mod, "local_get", side_effect=self.responses(denied=200)):
            with self.assertRaisesRegex(mod.GateError, "MCP_UNAUTHORIZED_NOT_401"):
                mod.check_local_gateway()

    def test_public_gateway_listener_rejected(self):
        with patch.object(mod, "local_get", side_effect=self.responses()), patch.object(mod, "listeners", return_value=["0.0.0.0:39450"]):
            with self.assertRaisesRegex(mod.GateError, "GATEWAY_WAN_LISTENER_FORBIDDEN"):
                mod.check_local_gateway()

    def test_plan_never_installs(self):
        with patch.object(mod.sys,"argv",["test","--expected-host","ai-test-host","--domain","ai.example.org"]), patch.object(mod,"require_state"), patch.object(mod,"check_backend"), patch.object(mod,"install") as install:
            self.assertEqual(mod.main(),0)
            install.assert_not_called()

    def test_invalid_domain_stops(self):
        with patch.object(mod.sys,"argv",["test","--expected-host","ai-test-host","--domain","https://ai.example.org/"]), patch.object(mod,"require_state") as state:
            self.assertEqual(mod.main(),2)
            state.assert_not_called()

if __name__ == "__main__":
    unittest.main()
