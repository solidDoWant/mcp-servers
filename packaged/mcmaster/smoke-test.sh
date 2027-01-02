#!/usr/bin/env bash
# Start the image as the cluster runs it (read-only root filesystem,
# non-root, no capabilities), run its unit tests, then check over MCP that it
# lists its tools. Nothing here reaches McMaster.
# Usage: packaged/mcmaster/smoke-test.sh <image>
set -euo pipefail

image="${1:?usage: smoke-test.sh <image>}"
expected=(get_filters get_part search)
hardened=(--read-only --tmpfs /tmp --user 65532:65532 --cap-drop ALL --security-opt no-new-privileges)

docker run --rm "${hardened[@]}" --network none "$image" python /app/test_server.py

name="smoke-$$"
# shellcheck disable=SC2329 # the EXIT trap runs it
cleanup() {
	docker rm -f "$name" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker run -d --name "$name" "${hardened[@]}" -p 127.0.0.1::8080 "$image" >/dev/null
port="$(docker port "$name" 8080/tcp | head -n1 | cut -d: -f2)"
url="http://127.0.0.1:$port"

for _ in $(seq 30); do
	curl -fsS "$url/healthz" >/dev/null 2>&1 && break
	sleep 1
done
curl -fsS "$url/healthz" >/dev/null

tools="$(curl -fsS "$url/mcp" -H 'Content-Type: application/json' \
	-H 'Accept: application/json, text/event-stream' \
	-d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' |
	sed -n 's/^data: //p' | jq -r '.result.tools[].name' | sort)"

status=0
for want in "${expected[@]}"; do
	grep -qx "$want" <<<"$tools" || { echo "missing tool: $want" >&2; status=1; }
done
if [[ "$status" != 0 ]]; then
	echo "tools listed:" >&2
	echo "$tools" >&2
	docker logs "$name" >&2
fi
exit "$status"
