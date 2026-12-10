#!/usr/bin/env bash
# Start the image as the cluster runs it (read-only root filesystem,
# non-root, no capabilities) with dummy keys, then check over MCP that it
# initializes and lists eBay's tools. Nothing here reaches eBay: the keys are
# checked only at the first call.
# Usage: packaged/ebay/smoke-test.sh <image>
set -euo pipefail

image="${1:?usage: smoke-test.sh <image>}"
expected=(query_ebay_api call_ebay_api query_ebay_graphql call_ebay_graphql)

creds="$(mktemp -d)"
name="smoke-$$"
# shellcheck disable=SC2329 # the EXIT trap runs it
cleanup() {
	docker rm -f "$name" >/dev/null 2>&1 || true
	rm -rf "$creds"
}
trap cleanup EXIT

printf 'EBAY_CLIENT_ID=dummy\nEBAY_CLIENT_SECRET=dummy\n' >"$creds/.env"
chmod 0755 "$creds"
chmod 0444 "$creds/.env"

docker run -d --name "$name" --read-only --tmpfs /tmp --user 65532:65532 \
	--cap-drop ALL --security-opt no-new-privileges \
	-v "$creds:/var/run/secrets/ebay:ro" -p 127.0.0.1::8080 "$image" >/dev/null
port="$(docker port "$name" 8080/tcp | head -n1 | cut -d: -f2)"
url="http://127.0.0.1:$port"

for _ in $(seq 30); do
	curl -fsS "$url/healthz" >/dev/null 2>&1 && break
	sleep 1
done
curl -fsS "$url/healthz" >/dev/null

mcp() {
	curl -fsS "$url/mcp" -H 'Content-Type: application/json' \
		-H 'Accept: application/json, text/event-stream' "$@"
}

headers="$(mktemp)"
mcp -D "$headers" -o /dev/null -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}'
session="$(awk -F': ' 'tolower($1)=="mcp-session-id"{print $2}' "$headers" | tr -d '\r')"
rm -f "$headers"
[[ -n "$session" ]] || { echo "no Mcp-Session-Id in the initialize response" >&2; exit 1; }

mcp -o /dev/null -H "Mcp-Session-Id: $session" -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'
tools="$(mcp -H "Mcp-Session-Id: $session" -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' |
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
