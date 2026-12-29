set -eu
cd /tmp/src
test "$(id -u)" != 0
test -d /tmp/deps/store
export CI=true NX_DAEMON=false NX_NO_CLOUD=true NX_ISOLATE_PLUGINS=false NX_NATIVE_COMMAND_RUNNER=false NX_TUI=false NX_INTERACTIVE=false NX_PARALLEL=2 NX_SKIP_NX_CACHE=true
export PATH=/tmp/deps/tool/node_modules/.bin:$PATH
export NODE_OPTIONS=--max-old-space-size=5060

export VITE_ASA_BUILD_REVISION="$VM101_REV" GITHUB_SHA="$VM101_REV" ASA_BUILD_REVISION="$VM101_REV" PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
pnpm install --offline --frozen-lockfile --store-dir /tmp/deps/store --ignore-scripts --reporter=append-only
pnpm nx run-many -t build --projects=api,web --parallel=2 --skip-nx-cache
test -s apps/api/dist/main.js
test -s apps/web/dist/index.html
