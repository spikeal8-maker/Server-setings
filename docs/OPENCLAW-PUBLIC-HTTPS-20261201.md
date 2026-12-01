> **Updated 2026-12-01 20:12 MSK — native OpenClaw login restored.** This supersedes the earlier requirement for outer Basic Auth. Site 15 remains HTTPS with certificate 14 and existing private upstream; native 1Panel site authentication is disabled at the owner's request. Proxy forwards Authorization to OpenClaw instead of stripping it. Native token authentication and device identity/pairing remain the authorization boundary. Independent read-only checks: private native HTTP config without token 401 (384cdd9f6c594d8190a247cd7af60788), native WebSocket connect without device identity rejected CONTROL_UI_DEVICE_IDENTITY_REQUIRED (07b3c1ea7a904a06b1b92dd0ad022df2). First change rolled back because loopback forwarded attribution is rejected; diagnosis 7e5f10a1df2f439b812193160185d350. Final native site change 8af530dc55924e4f9af0ab6618a45ff2: dashboard200, config without token401, HTTPS redirect, WS upgrade101. D2-R2 PID46548 external check dashboard200, certificate verification0, protected config401. H04 app2 WebUI set via native /apps/installed/config/update to https://openclaw.asa-lab.ru/ (3c50145a89074a40bc21956d590bd24b); OpenClaw, llama and ComfyUI container start times unchanged. Agent website binding is same-panel only; no duplicate site created. Browser device pairing and actual model response remain to verify. Historical Basic Auth user record retained inactive for rollback; no password/token in Git. Historical section below is evidence of prior setup, not current instructions.

# OpenClaw — public HTTPS acceptance 2026-12-01

## Actual accepted configuration

- H03 native 1Panel site 15: https://openclaw.asa-lab.ru, DNS A 94.29.44.211, certificate 14 (Let's Encrypt, auto-renew, expiry 2027-02-28).
- HTTP → HTTPS, TLS 1.2/1.3. Native site-level Basic Auth, owner account; no unauthenticated public gateway route. Password generated and kept in root-only H03 file `/var/lib/server-settings/openclaw-owner-login/login.txt`. Do not commit credentials or expose this file to the web. Owner retrieves via authenticated H03 file manager; change through site's Basic Auth settings as needed and remove obsolete plaintext after storing securely.
- H04 native agent 1 / app 2 `asa-openclaw` remains bound to loopback 18789, private Tailnet Serve TCP route to H03; no public raw port. Qwen and ComfyUI not restarted.
- Native gateway token auth and device pairing remain enabled. `allowTailscale=false`, exact HTTPS origin, auth rate limit preserved. Only `172.18.0.1/32` added to existing `127.0.0.1/32` trusted proxies because the observed Docker bridge peer produced `proxy_attribution_required`. Do not switch to trusted-proxy authentication, trust a whole subnet, or allow automatic device pairing. The bridge peer is a host/Tailnet trust boundary for forwarded-client attribution, not an identity credential; access to private raw routes must remain restricted to trusted devices.
- H03 OpenResty overwrites forwarded headers and removes outer Basic Authorization before upstream; native gateway authentication is a separate step. This configuration is for browser Control UI, not direct Bearer HTTP API clients.

## Accepted root proxy content (native 1Panel site 15)

```nginx
location ^~ / {
    proxy_pass http://100.107.107.119:18789;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-Port 443;
    proxy_set_header Forwarded "";
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Authorization "";
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
    proxy_buffering off;
    add_header Referrer-Policy "no-referrer" always;
    add_header X-Content-Type-Options "nosniff" always;
}
```

Site-level native Basic Auth must be enabled before attaching this upstream. Verify unauthenticated root, health and WebSocket all return 401; verify certificate validation, HTTP redirect and authenticated dashboard/WS. Initial publisher script `scripts/publish-openclaw-https.py` is superseded for activation by this runbook; its initial raw-public activation was not accepted.

## Evidence

- Native TLS and Basic Auth stage: 0484b93b44e94979b9b4d79d46a88f27.
- Authenticated proxy attempt rolled back when upstream denied attribution: cf2628dc0de244f3a73f1383d04b7b0d; diagnosis edca4d3b80064d3fab472ebcaf356a59 and 534432859307431b93adb20c67d09115.
- 2026-12-01 05:16:37 UTC: a19ff09de76c489e8dbd42e4fe268f10 successful native agent update, exact gateway configuration readback and unchanged llama/comfy start timestamps.
- 2026-12-01 05:17:18 UTC: 7b4554543f6643ca84a23e34513a0724 successful authenticated proxy. Upstream attributed dashboard HTTP200, valid Basic auth dashboard HTTP200, WebSocket upgrade101; anonymous root/health/WebSocket401. Automatic rollback to prior proxy on failure was implemented.
- D2-R2 curl PID15984: public HTTPS401, TLS verification0, HTTP301 to exact HTTPS URL.
- Rollback snapshots root-only H03 `/var/lib/server-settings/openclaw-owner-login/prior-proxy.conf` and H04 `/var/lib/asa-ai-host-baseline/openclaw-proxy-attribution-20261201/prior-config.json`. To quarantine use native 1Panel API to restore only the original root proxy (sink), not remove auth or certificates. Restore H04 gateway configuration only when necessary.

## Remaining acceptance

Owner must complete browser Basic Auth, enter the existing gateway token via Control UI if prompted, approve that specific device, and verify a real response from Qwen. HTTP101 verifies transport, not completed authenticated agent handshake. No new reboot, deep security audit, backup restore, or Telegram/MAX acceptance was performed in this scope. Do not mark those complete.
