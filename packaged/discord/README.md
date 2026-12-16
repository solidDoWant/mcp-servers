# discord

[PaSympa's Discord MCP server](https://github.com/PaSympa/discord-mcp) (`@pasympa/discord-mcp` 2.7.1, MIT), packaged as an image for toolgate, read-only. The server is run in its stdio mode, and [supergateway](https://github.com/supercorp-ai/supergateway) (4.4.0, MIT) serves it as Streamable HTTP at `/mcp` on port 8080, with `/healthz` for probes.

Discord has no MCP server of its own. This one was picked because it has a real read-only mode, a guild allow-list and toolset selection, and it is actively maintained. Its only image is on Docker Hub, hence this package.

## What it does

It reads a Discord server through a bot: channels, messages, threads, forum posts and search. The image fixes these settings (`gateway.json`):

- `DISCORD_MCP_READ_ONLY=true`: the server lists only the tools annotated read-only, and a call to any other tool fails as an unknown tool.
- `DISCORD_MCP_TOOLSETS=discovery,messages,forums`: no DM, webhook (whose read tool returns webhook tokens), member, role or moderation tools.
- `DISCORD_GUILD_MEMBERS=false`: the bot doesn't ask for the Server Members intent.

That leaves 15 tools, which `smoke-test.sh` checks exactly: list servers and channels, read a channel or thread, list threads, search one channel's recent messages or the whole server through Discord's own search, read pinned messages, reactions, attachment metadata (the files themselves stay on Discord's CDN), and forum channels, posts and tags.

The bot's Discord permissions are the real limit: give it only **View Channels** and **Read Message History** (permission integer 66560), and these settings are a second layer. Message text is written by whoever posts in the server: treat it as untrusted.

## Settings

- **Token and server:** a file named `.env` in `/var/run/secrets/discord/` (`DISCORD_SETTINGS_DIR` moves it):

  ```
  DISCORD_TOKEN=...
  DISCORD_ALLOWED_GUILDS=<server id>[,<server id>...]
  ```

  `DISCORD_ALLOWED_GUILDS` limits every call to those servers, whichever ID a call names. The server reads the file when a session starts.
- **The bot:** in the Discord Developer Portal, turn on the **Message Content** intent (without it, Discord returns empty text for other users' messages) and turn off **Public Bot**.
- **Network:** `discord.com` (the REST API) and the gateway websocket, `gateway.discord.gg` and the `*.discord.gg` host Discord names for resuming, on port 443.

## How it differs from the servers in `servers/`

- **Why not the upstream's HTTP mode.** It needs a static bearer token on every request, which toolgate can't send to an instance it starts, and it has no health endpoint.
- **Sessions.** supergateway runs in stateful mode: each MCP session gets its own server process, which logs in to Discord at its first tool call and keeps that connection. Stateless mode would start a process, and log in, for every request. A session idle for 30 minutes ends, and its next request gets HTTP 404, after which MCP clients (toolgate included) start a new session.
- **Logs.** supergateway's only levels either log every message in full or log nothing, so the image logs nothing. Errors still reach the caller as tool errors.
- **Memory.** About 170 MiB for the gateway and one session's server, plus about 100 MiB for each further concurrent session.

## Testing

`make smoke SERVER=discord` builds the image and runs `smoke-test.sh`, which starts it as the cluster runs it, with a dummy token, and checks that it lists exactly the 15 read-only tools. With a real bot token, call it like any other server:

```sh
docker run --rm -p 8080:8080 -v "$PWD/discord:/var/run/secrets/discord:ro" ghcr.io/soliddowant/mcp-discord:<version>
claude mcp add --transport http discord http://localhost:8080/mcp
```
