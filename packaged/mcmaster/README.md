# mcmaster

Search McMaster-Carr's catalog and look up part details. Unlike the other packaged servers, the upstream is a Python library rather than an MCP server: [frk2/mcmaster-cli](https://github.com/frk2/mcmaster-cli) (MIT), pinned by commit in the Dockerfile, behind our own small server (`server.py`).

## Tools

| Tool | What it does |
|---|---|
| `search` | Parts matching a query, with part number, product URL, package price and specs; multi-family results via `max_families`; or full part details if the query is a part number |
| `get_filters` | The spec columns and values that can narrow a search, with optional `column` and `contains` filtering |
| `get_part` | Single-part lookup: full specs, description, product images, 2D dimensional diagram GIFs, available 2D/3D CAD formats and URLs, datasheets (when published), discontinued status, and — when McMaster serves them — quantity price breaks and stock/delivery estimates |

### Endpoint availability notes

- Product image URLs and 2D dimensional diagram GIF URLs can be downloaded directly with `curl`.
- McMaster's anti-bot checks frequently return HTTP 403 to automated clients on `ItmPrsnttnDynamicDat.aspx` (live stock, delivery estimates, and quantity price breaks), direct CAD file downloads (`.STEP`, `.DXF`, `.DWG`, `.PDF`), and sometimes `ItmPrsnttnWebPart.aspx` under repeated requests. `get_part` degrades gracefully: it returns every section McMaster served, lists any refused sections in `unavailable`, and never disrupts the active `search` session.

## How it reaches McMaster

The library opens a headless Chromium once to get McMaster's session cookies, then calls the website's undocumented JSON endpoints over plain HTTP, one request a second at most. `get_part` loads the part page in headless Chromium and captures its XHR payloads. It needs HTTPS to `www.mcmaster.com` only. Sessions last up to six hours; the first call of each takes up to a minute. When McMaster refuses a fresh search session, the server waits five minutes before trying again.

McMaster's [terms](https://www.mcmaster.com/termsandconditions/) restrict automated access, and the server presents itself as desktop Chrome. Run this only if you accept that McMaster may block your address or account.

## Running

No settings or secrets. `MCP_PORT` overrides port 8080. The root filesystem may be read-only, with a writable `/tmp`. Give it about 1 GiB of memory for the browser.

Nothing is cached in the server; cache in the gateway.

## Tests

`make smoke SERVER=mcmaster` runs the unit tests in the image and checks the tool list. Neither reaches McMaster, so a change on McMaster's side only shows up in use.
