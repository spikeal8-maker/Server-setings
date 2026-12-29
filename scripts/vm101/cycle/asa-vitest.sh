# Runs inside the offline app container, after the ASA build.
set -eu
cd /tmp/src
test "$(id -u)" != 0
test "$(ls /sys/class/net)" = lo
case "$DATABASE_URL" in
  postgresql://test:*@127.0.0.1:5432/test) ;;
  *) exit 64 ;;
esac
export PATH=/tmp/deps/tool/node_modules/.bin:$PATH CI=true NO_COLOR=1
unset GITHUB_SHA ASA_BUILD_REVISION VITE_ASA_BUILD_REVISION GITHUB_ACTIONS
mkdir -p /tmp/vbin
ln -sf "$(command -v python3)" /tmp/vbin/python
export PATH="/tmp/vbin:$PATH"
export TEST_DATABASE_URL="${DATABASE_URL%/*}/asalab_test"
export ASA_APP_DB_PASSWORD="$(node -p "require('node:crypto').randomBytes(24).toString('hex')")"
export APP_TEST_DATABASE_URL="postgresql://asalab_app:$ASA_APP_DB_PASSWORD@127.0.0.1:5432/asalab_test"
node tools/provision-test-db.mjs >/tmp/prepare-vm101.log 2>&1 || { echo 'Disposable test DB provisioning failed'; exit 1; }
unset DATABASE_URL ASA_APP_DB_PASSWORD
node tools/migrate.mjs --check >/tmp/verify-vm101.log 2>&1 || { echo 'Migration check failed'; exit 1; }
# Vitest projects have their own excludes. Verify discovery before executing any suite.
cfg=vm101-vitest.config.ts
test ! -e "$cfg"
( set -C; cat >"$cfg" <<'VITEST'
import original from './vitest.config.ts'
const upstream = ['tests/admin/ai-llamacpp.pg.spec.ts','tests/admin/ai-token-budgets.pg.spec.ts']
const local = test => ({...test, exclude: [...(test.exclude || []), ...upstream]})
const test = local(original.test)
test.projects = original.test.projects.map(project => ({...project, test:local(project.test)}))
export default {...original, test}
VITEST
)
trap 'rm -f -- "$cfg"' EXIT
pnpm exec vitest list --filesOnly > /tmp/asa-discovered.txt
pnpm exec vitest list --filesOnly --config "$cfg" > /tmp/asa-local.txt
python3 -I - <<'CHECK'
from collections import Counter
import re
def files(path):
    text=re.sub(r'\x1b\[[0-9;]*[mK]','',open(path).read())
    return Counter(x.strip() for x in text.splitlines() if re.search(r'\.(?:spec|test)\.[a-z]+$',x.strip()))
all_files=files('/tmp/asa-discovered.txt')
local=files('/tmp/asa-local.txt')
expected=all_files.copy()
removed=0
for name in ['tests/admin/ai-llamacpp.pg.spec.ts','tests/admin/ai-token-budgets.pg.spec.ts']:
    for line in list(expected):
        if line.endswith(name):
            removed+=expected.pop(line)
if not local or expected!=local or not any(x.endswith("tests/portal/rls.spec.ts") for x in local):
    raise SystemExit('unexpected local Vitest selection')
print('VM101_SELECTION',sum(all_files.values()),sum(local.values()),removed,flush=True)
CHECK
pnpm exec vitest run --config "$cfg" --maxWorkers=2 --testTimeout=20000 --hookTimeout=90000 --reporter=dot
pnpm exec vitest run tests/portal/rls.spec.ts --maxWorkers=1 --testTimeout=20000 --reporter=dot
echo VM101_RLS_PASSED
