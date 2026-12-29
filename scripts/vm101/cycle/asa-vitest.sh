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
# Both files explicitly forbid execution outside GitHub Actions.
# Keep the separate upstream PostgreSQL gate mandatory for those fixtures.
pnpm exec vitest run --maxWorkers=2 --testTimeout=20000 --hookTimeout=90000 --reporter=dot \
  --exclude tests/admin/ai-llamacpp.pg.spec.ts --exclude tests/admin/ai-token-budgets.pg.spec.ts
pnpm exec vitest run tests/portal/rls.spec.ts --maxWorkers=1 --testTimeout=20000 --reporter=dot
echo VM101_RLS_PASSED
