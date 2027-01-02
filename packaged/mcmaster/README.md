# mcmaster

Search McMaster-Carr's catalog. Unlike the other packaged servers, the upstream is a Python library rather than an MCP server: [frk2/mcmaster-cli](https://github.com/frk2/mcmaster-cli) (MIT), pinned by commit in the Dockerfile, behind our own small server (`server.py`).

## Tools

| Tool | What it does |
|---|---|
| `search` | Parts matching a query, with part number, product URL, package price and specs; or the product families of a broad query |
| `get_filters` | The spec columns and values that can narrow a search |

There is no part lookup, stock, delivery estimate or CAD download. McMaster answers HTTP 403 to automated clients on those endpoints, so the server never calls them. A query that names a part gets its product page URL.

## How it reaches McMaster

The library opens a headless Chromium once to get McMaster's session cookies, then calls the website's undocumented JSON endpoints over plain HTTP, one request a second at most. It needs HTTPS to `www.mcmaster.com` only. Sessions last up to six hours; the first call of each takes up to a minute. When McMaster refuses a fresh session, the server waits five minutes before trying again.

McMaster's [terms](https://www.mcmaster.com/termsandconditions/) restrict automated access, and the library presents itself as desktop Chrome. Run this only if you accept that McMaster may block your address or account.

## Running

No settings or secrets. `MCP_PORT` overrides port 8080. The root filesystem may be read-only, with a writable `/tmp`. Give it about 1 GiB of memory for the browser.

Nothing is cached in the server; cache in the gateway.

## Tests

`make smoke SERVER=mcmaster` runs the unit tests in the image and checks the tool list. Neither reaches McMaster, so a change on McMaster's side only shows up in use.
