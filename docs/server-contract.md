# The server contract

Every server in this repository follows these rules, so that each one deploys, runs and is tested the same way. Reviewers check a new server against this page.

## Shape

- One Go package `main` in `servers/<name>/`, with its logic in `servers/<name>/internal/<name>/`. Code that two servers need goes in `internal/`.
- `main` calls `mcpserver.Main` and does nothing else. Configuration comes from environment variables, and secrets come from files whose paths are set in environment variables. The exception is a connection string, such as `CACHE_URL`, which may come straight from an environment variable set from a Secret. Never put a secret in a command-line argument.
- The image is `ghcr.io/soliddowant/mcp-<name>`. It contains the static binary on distroless, running as a non-root user, so it works with a read-only root filesystem and all capabilities dropped. Builds use `ko`, so a server has no Dockerfile.

## Protocol

- MCP over Streamable HTTP at `/mcp`, on port 8080 (`MCP_LISTEN_ADDR` overrides it), plus `GET /healthz` for probes.
- **Stateless by default.** The server keeps nothing between requests, so any replica can answer any request and a restart loses nothing. A server that really needs per-session state says why in its README.
- Logs are JSON on stdout.

## Tools

- **Failures are tool errors.** When an upstream call fails, return an error with a message that tells the model what went wrong (for example `Printables returned HTTP 403 …`). An empty result must mean that nothing was found, never that the request failed.
- **Bounded output.** Every list takes a limit with a sensible default and maximum. Long text, such as descriptions, is cut at a stated length. Return compact structured data, never raw HTML.
- **No bulk data in the conversation.** When a tool's result is a file, return a URL the agent can download (`curl -fL -o …`), not the bytes. Use the source site's own links when it has them.
- **Validate before calling upstream.** Reject bad input (unknown IDs, out-of-range limits) with a clear error and without making the upstream request.
- **Descriptions are the interface.** Tool and parameter descriptions are all the model knows about the server. Say what each tool is for, what the IDs it returns are for, and the limits that apply. Mark read-only tools with `ReadOnlyHint`.
- **Honest upstream identity.** Send a User-Agent naming the server and this repository unless the upstream refuses it.

## Caching

Cache when an upstream has a small quota or is slow, and its answers stay true for a while. Use `internal/cache`, never a home-made cache:

- **Backends.** Memory by default. A shared Redis-protocol server when `CACHE_URL` holds its `redis://` or `rediss://` connection string (set it from a Secret when it carries a password), with mutual TLS from `CACHE_TLS_CERT_FILE`, `CACHE_TLS_KEY_FILE` and `CACHE_TLS_CA_FILE`; answers and daily budgets then survive restarts and are shared by replicas. The package uses standard commands only (GET, SET with PX, INCRBY, EXPIREAT, MULTI/EXEC), so any Redis-compatible server works. Don't rely on one server's extensions.
- **What to cache.** Successful answers only. Give "not found" a short lifetime. Put a schema version in every key, and bump it when the shape of a cached value changes. Keys are hashed, so the store never holds the queries themselves.
- **Stale answers.** Keep entries past their lifetime (`CACHE_STALE_FOR`), and when the upstream fails, answer with the old entry and say so: its age, that it's stale, and the failure.
- **Budgets.** Count each upstream's calls per day with the package's budgets, below the upstream's own limits. With a shared store the count is exact across restarts and replicas; without one it resets on restart.
- **Say where answers came from.** Tool output says which answers came from the cache, and how old they are.

### A shared server

Several servers may share one Redis-protocol server. Give each its own ACL user with a password, limited to its key prefix (`CACHE_KEY_PREFIX`, the server's name by default) and channel prefix, with commands that list or count other servers' keys denied, and turn the `default` user off. As an ACL file:

```
user default off nopass ~* &* +@all
user electronic-components on >PASSWORD ~electronic-components:* &electronic-components:* +@all -@dangerous -@admin -scan -randomkey -dbsize
```

Keep `default`'s permissions when turning it off: Dragonfly checks the `AUTH` command itself against `default`'s permissions, so `user default off -@all` makes every sign-in fail. A Dragonfly operator still manages the server through its admin port as `default`.

Mutual TLS doesn't replace the ACL users. A client certificate only proves the client may connect; Dragonfly treats every such connection as `default` until it signs in, so on a shared server each service needs both its certificate and its own user.

To change users at runtime, delete and recreate one rather than use the `reset` rule, which Dragonfly doesn't support. Without the extra denies, `SCAN` and `RANDOMKEY` return other servers' key names and `DBSIZE` counts their keys. CI checks this isolation against Valkey and Dragonfly (`internal/cache`, `TestServer…`).

The ACL isolates data, not resources: one server can fill the store's memory and push out another's entries. That's fine for caches, which can always be fetched again.


- **Unit tests** call the tools through a real MCP client (`internal/mcptest`) against a fake upstream (`httptest`) with recorded responses in `testdata/`. They cover the mapping of each field, input validation, and every kind of upstream failure.
- **A tool-list golden file** (`testdata/tools.golden.json`) holds every tool's name, description and schemas. Any change to what clients see shows up as a diff in review. Rewrite it with `make golden`.
- **Live tests** (build tag `live`, test names containing `Live`) call the real upstream service. CI runs them every night, because most of these servers wrap undocumented APIs that can change without notice.

## Packaged servers

Some servers we want are published by others as stdio programs only, with no image. When one is worth running as it is rather than rewriting, it goes in `packaged/<name>/` instead of `servers/`. The rules above about Go, tools and tests are the upstream's business there; these apply instead:

- **Worth packaging.** The upstream is maintained, has a license that allows it, and does what we need without changes. Read its code before packaging it: what it sends where, what it writes to disk, what it logs.
- **The same image contract.** `ghcr.io/soliddowant/mcp-<name>`, Streamable HTTP at `/mcp` on port 8080, `GET /healthz`, a non-root user, a read-only root filesystem and no capabilities. supergateway serves the stdio server over HTTP. Secrets come from files, never arguments.
- **A Dockerfile, pinned.** Base images by digest, from the registries in `CLAUDE.md`. `package.json` names the exact upstream versions and the lock file pins the rest, so Renovate proposes each upgrade as a PR.
- **Patches only to fix bugs.** When the upstream has a bug that breaks what we use and hasn't released the fix, a patch may go in `packaged/<name>/patches/`, applied by the Dockerfile. The build must fail if a patch no longer applies. The README lists each patch with the reason and when to drop it; prefer the fix proposed upstream over one of our own.
- **A smoke test.** `packaged/<name>/smoke-test.sh <image>` starts the image as the cluster runs it, with dummy credentials, and checks over MCP that it lists the tools it should. `make smoke` and CI run it.
- **A README** that says where the upstream lives, its license, which version is packaged, what it can reach, and how it differs from the servers here (for example per-session state).

A library with no MCP server, in a language other than Go, may go here too when porting it isn't worth it. We then write the thin server, so the tool rules above apply to it (bounded output, tool errors, input checks, read-only hints), and its unit tests run in its smoke test.

## Releases

- Each server has its own version and its own `CHANGELOG.md`.
- Push the tag `<name>/v<semver>` (for example `printables/v0.1.0`) to publish the image. A packaged server's version is its own, not the upstream's: its CHANGELOG says which upstream version each release packages. The release workflow tests the code, pushes the image and creates a GitHub release.
- The homelab deploys servers from the toolgate catalog in `solidDoWant/infra-mk3` (`cluster/gitops/ai/toolgate/catalog/`), with the image pinned by digest. Renovate there opens a PR when a new version is published.
