# ebay

[eBay's own MCP server](https://github.com/eBay/npm-public-api-mcp) (`@ebay/npm-public-api-mcp` 1.2.0, Apache-2.0), packaged as an image for toolgate. The server speaks only stdio, so [supergateway](https://github.com/supercorp-ai/supergateway) (4.4.0, MIT) serves it as Streamable HTTP at `/mcp` on port 8080, with `/healthz` for probes.

## What it does

It finds and calls eBay's public APIs. In production eBay's server makes only REST `GET` requests and GraphQL queries, so it cannot change anything on eBay. Its four tools:

- `query_ebay_api` and `query_ebay_graphql` search eBay's API documentation (through eBay's own search service) for the endpoint or query that answers a question.
- `call_ebay_api` and `call_ebay_graphql` call it. The server sends every REST call to `api.ebay.com`, whatever host the model asks for, so the token never leaves eBay.

With app keys alone (an application token), the Browse API searches active listings and reads them. Listing titles and descriptions are written by sellers: treat them as untrusted text.

## Settings

- **Keys:** a file named `.env` in `/var/run/secrets/ebay/` (`EBAY_SETTINGS_DIR` moves it), with eBay's production keys from <https://developer.ebay.com/my/keys>:

  ```
  EBAY_CLIENT_ID=...
  EBAY_CLIENT_SECRET=...
  ```

  The server reads the file once, when it starts. It may also set `EBAY_REQUIRED_SCOPES` (space-separated; `https://api.ebay.com/oauth/api_scope` by default).
- The image sets `EBAY_API_ENV=production` and `EBAY_TOKEN_TYPE=application`. eBay's server doesn't support its sandbox.
- **Network:** `api.ebay.com` (tokens, the documentation search and the REST APIs) and `graphqlapi.ebay.com`, on port 443.

## How it differs from the servers in `servers/`

- **Sessions.** supergateway runs in stateful mode: each MCP session gets its own eBay server process, which keeps its token for its two hours. Stateless mode would start a process, and fetch a token, for every request. A session idle for 30 minutes ends, and its next request gets HTTP 404, after which MCP clients (toolgate included) start a new session.
- **Logs.** supergateway's only levels either log every message in full or log nothing, so the image logs nothing. Errors still reach the caller as tool errors.
- **Memory.** About 140 MiB for the gateway and one session's server, plus about 100 MiB for each further concurrent session.

## Testing

`make smoke SERVER=ebay` builds the image and runs `smoke-test.sh`, which starts it as the cluster runs it, with dummy keys, and checks that it lists the four tools. With real keys, call it like any other server:

```sh
docker run --rm -p 8080:8080 -v "$PWD/keys:/var/run/secrets/ebay:ro" ghcr.io/soliddowant/mcp-ebay:<version>
claude mcp add --transport http ebay http://localhost:8080/mcp
```
