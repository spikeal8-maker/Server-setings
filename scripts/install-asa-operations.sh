#!/usr/bin/env bash
# Installs only the additional private backend. Does not replace the live gateway.
set -Eeuo pipefail
SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ "${1:-}" != --apply ]]; then
  echo 'PLAN: install private ASA operations backend; existing ASA app/data and gateway are untouched.'
  echo 'Requires reviewed /etc/server-settings/asa-operations.json and .env, then --apply.'
  exit 0
fi
[[ "$EUID" == 0 ]] || { echo 'Run as root'; exit 1; }
CONF=/etc/server-settings/asa-operations.json
ENVFILE=/etc/server-settings/asa-operations.env
[[ -f "$CONF" && -f "$ENVFILE" ]] || { echo 'Missing private configuration'; exit 1; }
[[ "$(stat -c '%a' "$ENVFILE")" == 600 ]] || { echo 'Environment file must have mode 0600'; exit 1; }
python3 - "$CONF" "$SOURCE/scripts" <<'PY'
import json, pathlib, pwd, sys
c=json.loads(pathlib.Path(sys.argv[1]).read_text());i=c['installation']
assert pathlib.Path(i['root']).is_absolute() and pathlib.Path(i['root']).resolve()==pathlib.Path(i['root'])
sys.path.insert(0,sys.argv[2])
from asa_ops.host_profile import host_only, service_uid, standalone, validate
if not standalone(c):
    assert i['profile'] in ('production','staging') and isinstance(i['id'],str) and i['id']
    assert i['project'] and all(x.isalnum() or x in '_-' for x in i['project'])
if host_only(c):
    validate(c,sys.argv[1])
    from asa_ops.admin_executor import root_installation_identity
    if standalone(c):
        path=pathlib.Path(sys.argv[1]).with_name('asa-admin-executor.json')
        from asa_ops.admin_executor import trusted
        trusted(path, 0o600)
        executor=json.loads(path.read_text())
        assert executor['enabled'] is True and executor['operations_mode']==c['operations_mode']
        assert executor['identity_kind']==c['identity_kind'] and executor['hostname']==c['hostname']
        assert executor['installation_id']==i['id'] and executor['root']==i['root']
        assert executor['installation_instance_id']==i['installation_instance_id']
        assert executor['owner_uid']==service_uid(c)
        identity=root_installation_identity(executor)
    else:
        identity=root_installation_identity({'root':i['root'], 'installation_project':i['project'], 'installation_profile':i['profile']})
    assert identity['instanceId']==i['installation_instance_id']
else:
    assert pwd.getpwuid(i['owner_uid']).pw_uid!=0
    assert pathlib.Path(i['root']).stat().st_uid==i['owner_uid']
assert pwd.getpwuid(service_uid(c)).pw_uid!=0
from asa_ops.maintenance import validate_service_state
validate_service_state(i['state_root'],service_uid(c))
assert 1024<=c['port']<=65535
if not standalone(c):
    assert c['official_command']==['/opt/server-settings/bin/mcp-1panel','-transport','stdio','-access-level','full']
PY
OWNER="$(python3 - "$CONF" "$SOURCE/scripts" <<'PY'
import json,pathlib,pwd,sys
sys.path.insert(0,sys.argv[2])
from asa_ops.host_profile import service_uid
print(pwd.getpwuid(service_uid(json.loads(pathlib.Path(sys.argv[1]).read_text()))).pw_name)
PY
)"
PROFILE="$(python3 - "$CONF" "$SOURCE/scripts" <<'PY'
import json,pathlib,sys
sys.path.insert(0,sys.argv[2])
from asa_ops.host_profile import mode
c=json.loads(pathlib.Path(sys.argv[1]).read_text())
print(mode(c), c.get('identity_kind', 'asa-lab'))
PY
)"
read -r MODE IDENTITY_KIND <<< "$PROFILE"
STATE_ROOT="$(python3 - "$CONF" <<'PY'
import json,pathlib,sys
print(json.loads(pathlib.Path(sys.argv[1]).read_text())['installation']['state_root'])
PY
)"
WAS_ACTIVE="$(systemctl is-active asa-operations.service || true)"
# Never kill detached workers or modify application services to install the backend.
systemctl stop asa-operations.service 2>/dev/null || true
trap 'if [[ "$WAS_ACTIVE" == active ]]; then systemctl start asa-operations.service; fi' EXIT
python3 - "$STATE_ROOT" <<'PY'
import pathlib,sqlite3,sys
p=pathlib.Path(sys.argv[1])/'operations.sqlite3'
if p.exists():
 with sqlite3.connect(p.as_uri()+'?mode=ro',uri=True) as db:
  assert db.execute("SELECT count(*) FROM operations WHERE status IN ('queued','running')").fetchone()[0]==0,'Active worker: install deferred'
PY
# Existing server-settings directories may be private root-only. Grant only
# traversal and execution of the official binary to the installation owner.
command -v setfacl >/dev/null
setfacl -m u:"$OWNER":--x /opt/server-settings
if [[ "$IDENTITY_KIND" != standalone-host ]]; then
  setfacl -m u:"$OWNER":--x /opt/server-settings/bin
  setfacl -m u:"$OWNER":r-x /opt/server-settings/bin/mcp-1panel
fi
install -d -m 0755 /opt/server-settings/asa-operations/asa_ops
install -m 0644 "$SOURCE"/scripts/asa_ops/*.py /opt/server-settings/asa-operations/asa_ops/
if [[ ! -d /var/lib/server-settings ]]; then install -d -m 0700 /var/lib/server-settings; fi
install -d -m 0700 -o "$OWNER" -g "$(id -gn "$OWNER")" "$STATE_ROOT"
python3 - "$STATE_ROOT" "$OWNER" <<'PY'
import pathlib,subprocess,sys
# Grant traversal only on ancestors which deny the selected owner traversal.
# No read/list access or ownership changes are granted outside the state root.
for parent in reversed(pathlib.Path(sys.argv[1]).parents):
 if str(parent)!='/' and subprocess.run(['runuser','-u',sys.argv[2],'--','test','-x',str(parent)]).returncode!=0:
  subprocess.run(['setfacl','-m','u:'+sys.argv[2]+':--x',str(parent)],check=True)
PY
python3 - "$SOURCE/templates/asa-operations.service" "$OWNER" <<'PY'
import pathlib,sys
text=pathlib.Path(sys.argv[1]).read_text().replace('User=admins','User='+sys.argv[2])
import grp,pwd
text=text.replace('Group=admins','Group='+grp.getgrgid(pwd.getpwnam(sys.argv[2]).pw_gid).gr_name)
target=pathlib.Path('/etc/systemd/system/asa-operations.service')
target.write_text(text);target.chmod(0o644)
PY
if [[ "$MODE" != host-admin-only ]]; then
  install -m 0644 "$SOURCE/scripts/prepare-asa-maintenance.py" /opt/server-settings/asa-operations/prepare-asa-maintenance.py
  python3 /opt/server-settings/asa-operations/prepare-asa-maintenance.py --config "$CONF" --apply
fi
python3 -m compileall -q /opt/server-settings/asa-operations/asa_ops
systemctl daemon-reload
systemctl enable --now asa-operations.service
systemctl is-active --quiet asa-operations.service
trap - EXIT
echo 'Private backend started. Gateway switch is a separate reviewed 1Panel Compose API operation.'
