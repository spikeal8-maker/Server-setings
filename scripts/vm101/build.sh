#!/bin/bash
set -euo pipefail
rev=6cd495d74010e762e0ab6ce3ead31730f8ba572a
echo "Build mcp-1panel $rev with 1Panel 2.6.2 sort field"
[[ ${1:-} == --apply ]] || exit 0
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
cd "$dir"
curl -fsSL "https://codeload.github.com/1Panel-dev/mcp-1panel/tar.gz/$rev" | tar xz --strip-components=1
file=operations/database/list.go
test "$(grep -c 'OrderBy:  "created_at"' "$file")" = 1
sed -i 's/OrderBy:  "created_at"/OrderBy:  "createdAt"/' "$file"
docker run --rm --cpus=2 --memory=2g -v "$PWD:/src" -w /src golang:1.26.6-bookworm sh -c 'go mod verify && go build -mod=readonly -o /src/mcp-compatible .'
install -D -m755 mcp-compatible /opt/server-settings/bin/mcp-1panel-vm101
