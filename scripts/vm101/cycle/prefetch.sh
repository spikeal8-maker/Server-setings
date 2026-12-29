#!/bin/bash
set -eu
[[ $(hostname) == asa-school-test-01 ]]
echo "Plan: prepare pnpm store for a reviewed lock on VM101"
[[ ${1:-} == --apply ]] || exit 0
cd /var/cache/asa-cycle
test -f pnpm-lock.yaml
set -euo pipefail
id=$(sha256sum pnpm-lock.yaml|cut -d' ' -f1)
mkdir -p deps
python3 - <<'PY'
import yaml,re
x=yaml.safe_load(open('pnpm-lock.yaml'))
assert all(set(v['resolution'])=={'integrity'} and v['resolution']['integrity'].startswith('sha512-') for v in x['packages'].values())
assert not x.get('patchedDependencies')
print('verified packages',len(x['packages']))
PY
docker run --name vm101-fetch-asa --init -i --rm --read-only --cap-drop ALL --security-opt=no-new-privileges --cpus=2 --memory=4g --memory-swap=4g --pids-limit=160 --tmpfs /tmp:rw,exec,nosuid,nodev,size=3g,mode=1777,nr_inodes=250000 --user 65534:65534 -e HOME=/tmp -w /tmp node:22-bookworm-slim sh -ec '
mkdir deps; cd deps
cat >pnpm-lock.yaml
npm install --prefix /tmp/deps/tool pnpm@9.15.9 --ignore-scripts --no-audit --no-fund >&2
node tool/node_modules/pnpm/bin/pnpm.cjs fetch --ignore-scripts --store-dir /tmp/deps/store --config.fetch-retries=2 --config.fetch-retry-mintimeout=2000 >&2
tar cf - tool store' <pnpm-lock.yaml >deps/$id.tar.part 2>prefetch.log
mv deps/$id.tar.part deps/$id.tar
du -h deps/$id.tar;tail -3 prefetch.log
