"""MCP server for searching McMaster-Carr's catalog.

Wraps the mcmaster-cli library, which calls the JSON endpoints behind McMaster's
website, and serves two read-only tools over Streamable HTTP.

Only search is offered. McMaster refuses the per-part endpoints (price, stock,
specs and CAD lists) to automated clients, so this server never calls them.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TypeVar
from urllib.parse import quote

import anyio
from mcmaster import McMaster
from mcmaster import api as library
from mcmaster.errors import AuthenticationError, McMasterError, NoResults, SessionError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import PlainTextResponse

log = logging.getLogger("mcmaster-mcp")

DEFAULT_LIMIT = 20
MAX_LIMIT = 50
MAX_FAMILIES = 30
MAX_FILTER_VALUES = 60
MAX_TEXT = 200
MAX_QUERY = 200
SESSION_MAX_AGE = 6 * 3600
#: After McMaster refuses a fresh session, wait this long before trying again
#: rather than opening a browser for every call.
COOLDOWN = 300

T = TypeVar("T")


def value_matches(value: str, wanted: str) -> bool:
    """Whole-value match: "M3" matches "M3 × 0.5 mm" but not "M3.5 × 0.6 mm"."""
    value = (value or "").lower()
    wanted = (wanted or "").strip().lower()
    if not wanted:
        return False
    return re.search(r"(?<![a-z0-9.])" + re.escape(wanted) + r"(?!\.?[a-z0-9])", value) is not None


def listing_matches(listing: Any, filters: Dict[str, str]) -> bool:
    """Match filters against a row, whether or not its units are in the column name.

    A narrowed table renames "Lg." to "Lg., mm" and shows bare numbers, so a
    filter for "10 mm" must match "10" there.
    """
    for column, wanted in filters.items():
        for name, value in listing.specs.items():
            if library._column_matches(name, column):
                unit = name.partition(", ")[2]
                if value_matches(value, wanted) or (unit and value_matches(f"{value} {unit}", wanted)):
                    break
                return False
        else:
            return False
    return True


# The library's own matching gets both cases wrong. It looks these up by name
# at call time.
library._value_matches = value_matches
library._matches = listing_matches


class PartLookup(McMasterError):
    """The query named one part, which only a per-part request could describe."""

    def __init__(self, part_number: str) -> None:
        super().__init__(part_number)
        self.part_number = part_number


class SearchOnlyMcMaster(McMaster):
    def item(self, part_number: str, **_: Any) -> Any:
        raise PartLookup(part_number)


class Catalog:
    """The one McMaster session, shared by every call.

    The library is not thread-safe, so calls run one at a time. That also keeps
    the request rate to McMaster at the library's limit of one a second.
    """

    def __init__(self, factory: Callable[[], Any], clock: Callable[[], float] = time.monotonic) -> None:
        self._factory = factory
        self._clock = clock
        self._lock = threading.Lock()
        self._client: Any = None
        self._created = 0.0
        self._blocked_until = 0.0

    def _drop(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def call(self, fn: Callable[[Any], T]) -> T:
        with self._lock:
            if self._clock() < self._blocked_until:
                raise ToolError(
                    "McMaster is refusing this server's requests. "
                    f"Try again in {int(self._blocked_until - self._clock()) + 1} seconds."
                )
            if self._client is not None and self._clock() - self._created > SESSION_MAX_AGE:
                self._drop()
            try:
                if self._client is None:
                    self._client = self._factory()
                    self._created = self._clock()
                return fn(self._client)
            except (AuthenticationError, SessionError) as exc:
                self._drop()
                self._blocked_until = self._clock() + COOLDOWN
                log.warning("McMaster refused the session: %s", exc)
                raise ToolError(f"McMaster refused this server's session: {exc}") from exc


def new_client() -> SearchOnlyMcMaster:
    # The library keeps its cookies in a file and would reuse refused ones.
    cache = Path(os.environ.get("XDG_CACHE_HOME", "/tmp")) / "mcmaster"
    (cache / "session.json").unlink(missing_ok=True)
    return SearchOnlyMcMaster(cache_dir=cache, log=log.info)


def _cut(text: Any) -> str:
    text = str(text)
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def _check_query(query: str) -> str:
    query = (query or "").strip()
    if not query:
        raise ToolError("query must not be empty")
    if len(query) > MAX_QUERY:
        raise ToolError(f"query must be at most {MAX_QUERY} characters")
    return query


def _families(families: List[Any]) -> List[Dict[str, Any]]:
    return [{"title": f.title, "product_count": f.product_count} for f in families[:MAX_FAMILIES]]


def _listing(listing: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"part_number": listing.part_number, "url": listing.url}
    if listing.price is not None:
        out["price_usd"] = listing.price
    if listing.package_quantity:
        out["package_quantity"] = listing.package_quantity
    out["specs"] = {k: _cut(v) for k, v in listing.specs.items() if v}
    return out


def _run(catalog: Catalog, fn: Callable[[Any], T]) -> T:
    try:
        return catalog.call(fn)
    except (ToolError, PartLookup, NoResults):
        raise
    except McMasterError as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        log.exception("McMaster call failed")
        raise ToolError(f"McMaster call failed: {type(exc).__name__}: {exc}") from exc


def build_server(catalog: Catalog) -> MCPServer:
    server = MCPServer("mcmaster")
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

    @server.tool(annotations=read_only)
    def search(
        query: str,
        family: Optional[str] = None,
        filters: Optional[Dict[str, str]] = None,
        sort: Optional[str] = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Search McMaster-Carr's catalog (US industrial hardware, materials and tools).

        Returns parts with their part number, product page URL, package price in
        USD and specs. The first call after a while takes up to a minute.

        A broad query (such as "bearings") returns no listings, only `families`:
        product groups to pass back as `family` or to search by name. Results
        cover one family at a time.

        Put sizes, materials and threads in `filters`, not in `query`: a size
        written in the query may be ignored.

        This server can't look up one part: no stock, delivery estimate, CAD
        files or full data sheet. Give the user the product URL for those.

        Args:
            query: The kind of part, such as "socket head cap screw".
            family: Part of a family's title, to pick which family to list.
            filters: Spec column to value, such as {"Thread Size": "M3"}. Use
                get_filters for the exact columns and values.
            sort: "price", "price-desc", "part" or a spec column name.
            limit: How many listings to return, 1 to 50.
            offset: How many listings to skip, for paging.
        """
        query = _check_query(query)
        if not 1 <= limit <= MAX_LIMIT:
            raise ToolError(f"limit must be from 1 to {MAX_LIMIT}")
        if offset < 0:
            raise ToolError("offset must not be negative")
        try:
            results = _run(
                catalog,
                lambda c: c.search(
                    query, family=family, filters=filters, sort=sort, limit=limit, offset=offset
                ),
            )
        except PartLookup as exc:
            return {
                "total": 0,
                "listings": [],
                "note": f"{query!r} names part {exc.part_number}, and this server can't look up one part. "
                "Open its product page, or search by description.",
                "url": f"https://www.mcmaster.com/{quote(exc.part_number)}/",
            }
        except NoResults as exc:
            return {"total": 0, "listings": [], "note": str(exc)}
        return {
            "total": results.total,
            "product_family": results.product_family,
            "url": results.url,
            "listings": [_listing(item) for item in results.listings],
            "families": _families(results.families),
        }

    @server.tool(annotations=read_only)
    def get_filters(query: str, family: Optional[str] = None) -> Dict[str, Any]:
        """List the spec columns and values that can narrow a McMaster-Carr search.

        Pass them to search as `filters`. An empty result means the query has no
        product table to filter: search it first and pick a family.

        Args:
            query: The same query as for search.
            family: The same family as for search.
        """
        query = _check_query(query)
        try:
            facets = _run(catalog, lambda c: c.facets(query, family=family))
        except (NoResults, PartLookup):
            facets = {}
        return {
            "filters": {
                column: {"values": [_cut(v) for v in values[:MAX_FILTER_VALUES]], "total": len(values)}
                for column, values in facets.items()
            }
        }

    @server.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok\n")

    return server


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","logger":"%(name)s","msg":%(message)r}')
    server = build_server(Catalog(new_client))

    async def serve() -> None:
        await server.run_streamable_http_async(
            host="0.0.0.0", port=int(os.environ.get("MCP_PORT", "8080")), stateless_http=True
        )

    anyio.run(serve)


if __name__ == "__main__":
    main()
