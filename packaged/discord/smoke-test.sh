#!/usr/bin/env bash
# Start the image as the cluster runs it (read-only root filesystem,
# non-root, no capabilities) with a dummy bot token, then check over MCP that
# it initializes and lists exactly the read-only tools below: no tool that
# writes to Discord. Nothing here reaches Discord: the server logs in only at
# the first tool call.
# Usage: packaged/discord/smoke-test.sh <image>
set -euo pipefail

image="${1:?usage: smoke-test.sh <image>}"
expected=(
	discord_fetch_pinned_messages
	discord_find_channel_by_name
	discord_get_forum_channels
	discord_get_forum_post
	discord_get_forum_tags
	discord_get_guild_info
	discord_get_message_attachments
	discord_get_reactions
	discord_list_channel_threads
	discord_list_channels
	discord_list_forum_threads
	discord_list_guilds
	discord_read_messages
	discord_search_guild_messages
	discord_search_messages
)

creds="$(mktemp -d)"
name="smoke-$$"
# shellcheck disable=SC2329 # the EXIT trap runs it
cleanup() {
	docker rm -f "$name" >/dev/null 2>&1 || true
	rm -rf "$creds"
}
trap cleanup EXIT

printf 'DISCORD_TOKEN=dummy\nDISCORD_ALLOWED_GUILDS=1\n' >"$creds/.env"
chmod 0755 "$creds"
chmod 0444 "$creds/.env"

docker run -d --name "$name" --read-only --tmpfs /tmp --user 65532:65532 \
	--cap-drop ALL --security-opt no-new-privileges \
	-v "$creds:/var/run/secrets/discord:ro" -p 127.0.0.1::8080 "$image" >/dev/null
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
want="$(printf '%s\n' "${expected[@]}" | sort)"
if [[ "$tools" != "$want" ]]; then
	echo "the tool list differs from the expected read-only set (< expected, > listed):" >&2
	diff <(echo "$want") <(echo "$tools") >&2 || true
	status=1
fi
if [[ "$status" != 0 ]]; then
	echo "tools listed:" >&2
	echo "$tools" >&2
	docker logs "$name" >&2
fi
exit "$status"
