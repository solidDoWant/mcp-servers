"""MCP server for McMaster-Carr's catalog.

Wraps the mcmaster-cli library, which calls the JSON endpoints behind McMaster's
website, and serves three read-only tools over Streamable HTTP: `search`,
`get_filters`, and `get_part`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, TypeVar
from urllib.parse import quote

import anyio
from mcmaster import McMaster
from mcmaster import _browse as browse_mod
from mcmaster import _parse as parse_mod
from mcmaster import api as library
from mcmaster import models
from mcmaster.client import BASE
from mcmaster.errors import AuthenticationError, McMasterError, NoResults, SessionError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from playwright.sync_api import sync_playwright
from starlette.requests import Request
from starlette.responses import PlainTextResponse

log = logging.getLogger("mcmaster-mcp")

DEFAULT_LIMIT = 20
MAX_LIMIT = 200
MAX_FAMILIES = 100
MAX_SEARCH_FAMILIES = 5
MAX_FILTER_VALUES = 200
MAX_TEXT = 200
MAX_DESCRIPTION = 4000
MAX_QUERY = 200
MAX_PART_NUMBER = 64
SESSION_MAX_AGE = 6 * 3600
#: After McMaster refuses a fresh session, wait this long before trying again
#: rather than opening a browser for every call.
COOLDOWN = 300
PART_PAGE_WAIT_SECONDS = 6.0

_PART_NUMBER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DOC_URL_RE = re.compile(r"/mv[A-Za-z0-9_./%-]+\.(?:pdf|PDF)(?:\?[^\"'\s<>]*)?")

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


_orig_build_columns = parse_mod.build_columns


def friendly_column_name(name: str) -> str:
    """Replace mcmaster-cli's opaque fallback names with clearer labels."""
    if name == "group_1":
        return "Product Group"
    if name.startswith("group_") and name[6:].isdigit():
        return f"Product Group {name[6:]}"
    if name == "pack":
        return "Pack Option"
    if name.startswith("option_") and name[7:].isdigit():
        return f"Option {name[7:]}"
    return name


def build_columns_friendly(table: Dict[str, Any]) -> List[parse_mod.Column]:
    """Rename fallback column names while keeping McMaster's real column names."""
    columns = _orig_build_columns(table)
    seen: Dict[str, int] = {}
    for col in columns:
        base = friendly_column_name(col.name)
        count = seen.get(base, 0) + 1
        seen[base] = count
        col.name = base if count == 1 else f"{base} ({count})"
    return columns


# Patch mcmaster-cli's matching and column naming at import time; the library
# looks these functions up by module global name at call time.
library._value_matches = value_matches
library._matches = listing_matches
parse_mod.build_columns = build_columns_friendly


@dataclass
class PartPageCapture:
    """Raw HTTP responses observed while loading a McMaster part page."""

    item_status: Optional[int] = None
    item_text: str = ""
    dynamic_status: Optional[int] = None
    dynamic_text: str = ""
    stock_status: Optional[int] = None
    stock_text: str = ""


@dataclass
class PartLookupResult:
    """Structured result for a single-part lookup, tolerating partial 403s."""

    part_number: str
    url: str
    discontinued: bool = False
    discontinued_message: str = ""
    item: Optional[models.Item] = None
    diagrams_2d: List[Dict[str, Any]] = field(default_factory=list)
    documents: List[Dict[str, str]] = field(default_factory=list)
    unavailable: List[str] = field(default_factory=list)
    note: str = ""


def _cut(text: Any, limit: int = MAX_TEXT) -> str:
    text = str(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_2d_diagrams(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract 2D dimensional diagram GIF URLs from ItmPrsnttnWebPart."""
    layout = payload.get("ImageLayoutComponentDat") or {}
    carousel = layout.get("CADImageCarouselData") or {}
    thumb = parse_mod.absolutise(carousel.get("ThumbnailSrc") or "")
    diagrams: List[Dict[str, Any]] = []
    seen: set = set()
    for entry in carousel.get("CADImageDataList") or []:
        large = parse_mod.absolutise(entry.get("ImageSrcLarge") or entry.get("ImageSrcSmall") or "")
        small = parse_mod.absolutise(entry.get("ImageSrcSmall") or "")
        primary = large or small
        if not primary or primary in seen:
            continue
        seen.add(primary)
        diagram: Dict[str, Any] = {"url": primary}
        if small and small != primary:
            diagram["small_url"] = small
        if thumb:
            diagram["thumbnail_url"] = thumb
        alt = (entry.get("ImageAltTxt") or "").strip()
        if alt:
            diagram["alt"] = _cut(alt)
        diagrams.append(diagram)
    return diagrams


def parse_documents(payload: Dict[str, Any]) -> List[Dict[str, str]]:
    """Extract non-CAD document/datasheet links (e.g. SDS, RoHS PDFs) if present."""
    filtered = {k: v for k, v in payload.items() if k != "CadDownloadInfo"}
    raw = json.dumps(filtered)
    docs: List[Dict[str, str]] = []
    seen: set = set()
    for match in _DOC_URL_RE.findall(raw):
        url = parse_mod.absolutise(match)
        if url in seen:
            continue
        seen.add(url)
        low = match.lower()
        kind = "sds" if ("sds" in low or "msds" in low) else "datasheet"
        docs.append({"kind": kind, "url": url})
    return docs


def parse_part_capture(
    part_number: str,
    capture: PartPageCapture,
    *,
    discontinued_hint: bool = False,
) -> PartLookupResult:
    """Turn captured part-page responses into a PartLookupResult."""
    url = f"{BASE}/{quote(part_number)}/"
    result = PartLookupResult(
        part_number=part_number,
        url=url,
        discontinued=discontinued_hint,
    )

    if capture.item_status == 200 and capture.item_text:
        try:
            payload = parse_mod.loads(capture.item_text)
        except McMasterError as exc:
            result.unavailable.append("part_details")
            result.note = f"Could not parse McMaster part details: {exc}"
        else:
            item = parse_mod.parse_item(payload)
            if not item.part_number:
                item.part_number = part_number
                item.url = url
            result.item = item
            result.diagrams_2d = parse_2d_diagrams(payload)
            result.documents = parse_documents(payload)
    else:
        result.unavailable.append("part_details")

    if capture.dynamic_status == 200 and capture.dynamic_text:
        try:
            pricing = parse_mod.parse_pricing(json.loads(capture.dynamic_text.lstrip("\ufeff")))
        except ValueError:
            result.unavailable.append("pricing_and_price_breaks")
        else:
            if result.item is not None:
                result.item.price_text = pricing.price_text
                result.item.price = pricing.price
                result.item.unit = pricing.unit
                result.item.price_breaks = pricing.breaks
                result.item.discontinued = pricing.discontinued or discontinued_hint
                result.item.discontinued_message = pricing.discontinued_message
            result.discontinued = pricing.discontinued or discontinued_hint
            result.discontinued_message = pricing.discontinued_message
    else:
        result.unavailable.append("pricing_and_price_breaks")

    if capture.stock_status == 200 and capture.stock_text:
        try:
            stock = parse_mod.parse_stock(json.loads(capture.stock_text.lstrip("\ufeff")))
        except ValueError:
            result.unavailable.append("stock_and_delivery")
        else:
            if result.item is not None:
                result.item.stock = stock
    else:
        result.unavailable.append("stock_and_delivery")

    if result.unavailable and not result.note:
        refused = []
        if capture.item_status == 403:
            refused.append("part details")
        if capture.dynamic_status == 403:
            refused.append("pricing/price breaks")
        if capture.stock_status == 403:
            refused.append("stock/delivery")
        if refused:
            result.note = (
                f"McMaster returned HTTP 403 for {', '.join(refused)} on this automated request. "
                f"Open {url} in a browser for those fields."
            )
    return result


def fetch_part_page(part_number: str) -> PartPageCapture:
    """Load a McMaster part page in headless Chromium and capture its XHR payloads."""
    capture = PartPageCapture()
    url = f"{BASE}/{quote(part_number)}/"

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            major = (browser.version or "131.0.0.0").split(".")[0]
            ua = browse_mod._desktop_user_agent(browser.version)
            ctx = browser.new_context(
                viewport={"width": 1440, "height": 1000},
                locale="en-US",
                timezone_id="America/Los_Angeles",
                user_agent=ua,
            )
            page = ctx.new_page()
            try:
                cdp = ctx.new_cdp_session(page)
                cdp.send(
                    "Emulation.setUserAgentOverride",
                    {
                        "userAgent": ua,
                        "acceptLanguage": "en-US,en;q=0.9",
                        "platform": "Linux x86_64",
                        "userAgentMetadata": {
                            "brands": [
                                {"brand": "Google Chrome", "version": major},
                                {"brand": "Chromium", "version": major},
                                {"brand": "Not_A Brand", "version": "24"},
                            ],
                            "fullVersionList": [
                                {"brand": "Google Chrome", "version": f"{major}.0.0.0"},
                                {"brand": "Chromium", "version": f"{major}.0.0.0"},
                                {"brand": "Not_A Brand", "version": "24.0.0.0"},
                            ],
                            "platform": "Linux",
                            "platformVersion": "6.6.0",
                            "architecture": "x86",
                            "model": "",
                            "mobile": False,
                        },
                    },
                )
            except Exception:  # noqa: BLE001 - best-effort client hints alignment
                pass

            def on_response(resp: Any) -> None:
                resp_url = resp.url
                try:
                    if "ItmPrsnttnWebPart.aspx" in resp_url:
                        capture.item_status = resp.status
                        if resp.status == 200:
                            capture.item_text = resp.text()
                    elif "ItmPrsnttnDynamicDat.aspx" in resp_url:
                        if "acttxt=dynamicdat" in resp_url:
                            capture.dynamic_status = resp.status
                            if resp.status == 200:
                                capture.dynamic_text = resp.text()
                        elif "acttxt=getstockstatus" in resp_url:
                            capture.stock_status = resp.status
                            if resp.status == 200:
                                capture.stock_text = resp.text()
                except Exception:  # noqa: BLE001 - ignore unreadable body
                    pass

            page.on("response", on_response)
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            deadline = time.monotonic() + PART_PAGE_WAIT_SECONDS
            while time.monotonic() < deadline:
                if (
                    capture.item_status is not None
                    and capture.dynamic_status is not None
                    and capture.stock_status is not None
                ):
                    break
                page.wait_for_timeout(200)
        finally:
            browser.close()

    return capture


def _select_query_specs(
    answer: parse_mod.SearchAnswer,
    filters: Optional[Dict[str, str]],
) -> Tuple[List[str], List[Dict[str, str]], List[List[Dict[str, str]]]]:
    """Collect spec entity IDs parsed from the query, including primary ambiguous readings.

    McMaster puts sizes like "M3" in ``IISpecsAmbiguous`` (e.g. thread size M3
    vs drive size 3 mm). Applying the first candidate prevents "M3 screw" from
    ignoring the size altogether, unless the caller already filtered that
    attribute explicitly.
    """
    explicit_cols = [c.strip().lower() for c in (filters or {})]
    spec_entities: List[str] = []
    applied: List[Dict[str, str]] = []
    ambiguous_out: List[List[Dict[str, str]]] = []

    def already_filtered(attr: str) -> bool:
        attr_low = (attr or "").strip().lower()
        return any(library._column_matches(attr_low, col) or library._column_matches(col, attr_low) for col in explicit_cols)

    for spec in answer.specs:
        vid = spec.get("value_id")
        if vid is not None:
            spec_entities.append(str(vid))
            applied.append({"attribute": spec.get("attribute", ""), "value": spec.get("value", "")})

    for group in answer.ambiguous_specs:
        clean_group = [
            {"attribute": s.get("attribute", ""), "value": s.get("value", "")}
            for s in group
            if s.get("value_id") is not None
        ]
        if not clean_group:
            continue
        ambiguous_out.append(clean_group)
        primary = next((s for s in group if s.get("value_id") is not None), None)
        if primary is not None and not already_filtered(primary.get("attribute", "")):
            spec_entities.append(str(primary["value_id"]))
            applied.append({"attribute": primary.get("attribute", ""), "value": primary.get("value", "")})

    return spec_entities, applied, ambiguous_out


class EnhancedMcMaster(McMaster):
    """McMaster client with URL-encoded Referer, ambiguous-spec handling, multi-family search, and part lookup."""

    def __init__(
        self,
        *args: Any,
        part_fetcher: Callable[[str], PartPageCapture] = fetch_part_page,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._part_fetcher = part_fetcher

    def _content_webpart(
        self,
        result_id: int,
        search_name: str,
        events: List[Dict[str, Any]],
    ) -> Any:
        # URL-encode search_name so trademark symbols (e.g. "Loctite®") don't
        # raise UnicodeEncodeError in httpx's ASCII header encoder.
        encoded_name = quote(search_name.replace(" ", "+"), safe="+")
        response = self.session.get(
            self._path("Navigate/ContentWebPart.aspx"),
            params={
                "cntnrIDtxt": "ProdPageContent",
                "srchidtxt": str(result_id),
                "srchrslttxt": search_name,
                "cssAlias": "undefined",
                "useSpecSearchConversionLogicToggle": "true",
                "ServerHorizontalPivotNonNullCheck": "true",
                "clientNavigationEvents": json.dumps(events, separators=(",", ":")),
                "useEs6": "true",
                "features": library.CONTENT_FEATURES,
            },
            referer=library.SEARCH_TERM_URL.format(query=encoded_name),
        )
        return parse_mod.loads(response.text)

    def lookup_part(self, part_number: str) -> PartLookupResult:
        """Fetch details for a single part number without disrupting the search session on 403."""
        part_number = (part_number or "").strip()
        discontinued_hint = False
        canonical = part_number
        try:
            answer = self._search_answer(part_number)
            if answer.kind == "part" and answer.part_number:
                canonical = answer.part_number
                discontinued_hint = answer.discontinued
        except McMasterError:
            pass

        capture = self._part_fetcher(canonical)
        return parse_part_capture(canonical, capture, discontinued_hint=discontinued_hint)

    def search_enhanced(
        self,
        query: str,
        *,
        limit: Optional[int] = None,
        offset: int = 0,
        filters: Optional[Dict[str, str]] = None,
        family: Optional[str] = None,
        sort: Optional[str] = None,
        max_families: int = 1,
    ) -> Tuple[Optional[models.SearchResults], Optional[PartLookupResult], List[Dict[str, str]], List[List[Dict[str, str]]]]:
        query = (query or "").strip()
        if not query:
            raise McMasterError("query must not be empty")

        answer = self._search_answer(query)
        if answer.kind == "part" and answer.part_number:
            capture = self._part_fetcher(answer.part_number)
            part = parse_part_capture(
                answer.part_number, capture, discontinued_hint=answer.discontinued
            )
            return None, part, [], []

        if not answer.result_id:
            if answer.unions:
                first = answer.unions[0]
                specs = list(first["specs"])
                for group in first["ambiguous_specs"]:
                    if group and group[0].get("value_id") is not None:
                        specs.append(group[0])
                        break
                answer = parse_mod.SearchAnswer(
                    kind="term",
                    result_id=first["result_id"],
                    name=first["name"] or None,
                    specs=specs,
                )
            else:
                readings = library._describe_specs(answer.specs, answer.ambiguous_specs)
                if readings:
                    raise NoResults(query, f"McMaster reads {query!r} as {readings}")
                raise NoResults(query)

        spec_entities, applied_specs, ambiguous_specs = _select_query_specs(answer, filters)

        if filters:
            probe, _, _, _ = self._fetch_table(answer.result_id, answer.name or query, family)
            spec_entities.extend(
                library._resolve_spec_entities(parse_mod.build_filter_index(probe), filters)
            )

        payload, tile, tiles, matched = self._fetch_table(
            answer.result_id,
            answer.name or query,
            family,
            spec_entities=spec_entities or None,
        )
        if family and tiles and not matched:
            available = ", ".join(f.title for f in tiles[:8])
            raise McMasterError(f"no product family matching {family!r} (available: {available})")

        table = parse_mod.parse_table(
            payload,
            product_family=(tile.title if tile else None),
            families=tiles,
        )
        if not table.rows and not parse_mod.find_tables(payload):
            if tiles:
                results = models.SearchResults(
                    query=query,
                    url=library.SEARCH_TERM_URL.format(query=quote(query.replace(" ", "+"), safe="+")),
                    search_type="term",
                    total=sum(f.product_count for f in tiles),
                    listings=[],
                    result_id=answer.result_id,
                    product_family=None,
                    search_name=answer.name,
                    families=tiles,
                )
                return results, None, applied_specs, ambiguous_specs
            raise NoResults(query)

        listings = list(table.rows)
        loaded_families = [table.product_family] if table.product_family else []

        # Optionally pull additional organizing families in the same call.
        if family is None and max_families > 1 and tiles:
            extra_tiles = [
                t
                for t in tiles
                if t.kind == "ORGANIZING" and (tile is None or t.family_id != tile.family_id)
            ][: max_families - 1]
            seen = {(l.part_number, l.price_text, l.package_quantity) for l in listings}
            for extra in extra_tiles:
                epayload, etile, _, _ = self._fetch_table(
                    answer.result_id,
                    answer.name or query,
                    extra.title,
                    spec_entities=spec_entities or None,
                )
                etable = parse_mod.parse_table(
                    epayload,
                    product_family=(etile.title if etile else extra.title),
                    families=tiles,
                )
                if etable.product_family:
                    loaded_families.append(etable.product_family)
                for row in etable.rows:
                    key = (row.part_number, row.price_text, row.package_quantity)
                    if row.part_number and key not in seen:
                        seen.add(key)
                        listings.append(row)

        if filters:
            listings = [l for l in listings if library._matches(l, filters)]

        if sort:
            listings = library.sort_listings(listings, sort)

        total = len(listings)
        listings = listings[offset:] if offset else listings
        if limit is not None:
            listings = listings[:limit]

        product_family = (
            ", ".join(loaded_families) if len(loaded_families) > 1 else table.product_family
        )
        results = models.SearchResults(
            query=query,
            url=library.SEARCH_TERM_URL.format(query=quote(query.replace(" ", "+"), safe="+")),
            search_type="term",
            total=total,
            listings=listings,
            result_id=answer.result_id,
            product_family=product_family,
            search_name=answer.name,
            families=table.families,
        )
        return results, None, applied_specs, ambiguous_specs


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


def new_client() -> EnhancedMcMaster:
    # The library keeps its cookies in a file and would reuse refused ones.
    cache = Path(os.environ.get("XDG_CACHE_HOME", "/tmp")) / "mcmaster"
    (cache / "session.json").unlink(missing_ok=True)
    return EnhancedMcMaster(cache_dir=cache, log=log.info)


def _check_query(query: str) -> str:
    query = (query or "").strip()
    if not query:
        raise ToolError("query must not be empty")
    if len(query) > MAX_QUERY:
        raise ToolError(f"query must be at most {MAX_QUERY} characters")
    return query


def _check_part_number(part_number: str) -> str:
    part_number = (part_number or "").strip()
    if not part_number:
        raise ToolError("part_number must not be empty")
    if len(part_number) > MAX_PART_NUMBER or not _PART_NUMBER_RE.match(part_number):
        raise ToolError(f"invalid part_number: {part_number!r}")
    return part_number


def _families(families: List[Any]) -> List[Dict[str, Any]]:
    return [{"title": f.title, "product_count": f.product_count} for f in families[:MAX_FAMILIES]]


def _listing(listing: Any, *, include_family: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {"part_number": listing.part_number, "url": listing.url}
    if include_family and listing.product_family:
        out["product_family"] = listing.product_family
    if listing.price is not None:
        out["price_usd"] = listing.price
    if listing.package_quantity:
        out["package_quantity"] = listing.package_quantity
    out["specs"] = {k: _cut(v) for k, v in listing.specs.items() if v}
    return out


def _format_part(result: PartLookupResult) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "part_number": result.part_number,
        "url": result.url,
        "discontinued": result.discontinued,
    }
    if result.discontinued_message:
        out["discontinued_message"] = _cut(result.discontinued_message, MAX_DESCRIPTION)

    item = result.item
    if item is not None:
        if item.title:
            out["title"] = _cut(item.title, MAX_TEXT * 2)
        if item.short_title:
            out["short_title"] = _cut(item.short_title)
        if item.variant_description:
            out["variant_description"] = _cut(item.variant_description)
        if item.description:
            out["description"] = _cut(item.description, MAX_DESCRIPTION)
        if item.breadcrumbs:
            out["breadcrumbs"] = [_cut(b) for b in item.breadcrumbs]
        if item.price is not None:
            out["price_usd"] = item.price
        if item.price_text:
            out["price_text"] = _cut(item.price_text)
        if item.unit:
            out["unit"] = _cut(item.unit)
        if item.price_breaks:
            out["price_breaks"] = [
                {
                    "quantity": _cut(pb.quantity),
                    "price_text": _cut(pb.price_text),
                    **({"price_usd": pb.price} if pb.price is not None else {}),
                }
                for pb in item.price_breaks
            ]
        if item.stock:
            out["stock"] = _cut(item.stock)
        if item.specs:
            out["specs"] = {k: _cut(v) for k, v in item.specs.items() if v}
        if item.spec_groups:
            out["spec_groups"] = [
                {
                    "name": _cut(g.name),
                    "specs": [{"name": _cut(s["name"]), "value": _cut(s["value"])} for s in g.specs],
                }
                for g in item.spec_groups
            ]
        if item.images:
            out["images"] = [
                {
                    "url": img.large_url or img.url or img.small_url,
                    **({"small_url": img.small_url} if img.small_url else {}),
                    **({"thumbnail_url": img.thumbnail_url} if img.thumbnail_url else {}),
                    **({"alt": _cut(img.alt)} if img.alt else {}),
                    **({"caption": _cut(img.caption)} if img.caption else {}),
                }
                for img in item.images
            ]
        if item.cad_files:
            out["cad_files"] = [
                {
                    "name": _cut(cad.name),
                    "dimension": cad.dimension,
                    "extension": cad.extension,
                    "simplified": cad.simplified,
                    "url": cad.url,
                }
                for cad in item.cad_files
            ]
            out["cad_formats"] = [cad.name for cad in item.cad_files]

    if result.diagrams_2d:
        out["diagrams_2d"] = result.diagrams_2d
    if result.documents:
        out["documents"] = result.documents
    if result.unavailable:
        out["unavailable"] = result.unavailable
    if result.note:
        out["note"] = result.note
    return out


def _run(catalog: Catalog, fn: Callable[[Any], T]) -> T:
    try:
        return catalog.call(fn)
    except (ToolError, NoResults):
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
        max_families: int = 1,
    ) -> Dict[str, Any]:
        """Search McMaster-Carr's catalog (US industrial hardware, materials and tools).

        Returns parts with their part number, product page URL, package price in
        USD and specs, or full part details if `query` is a part number. The
        first call after a while takes up to a minute.

        A broad query (such as "bearings") returns no listings, only `families`:
        product groups to pass back as `family` or to search by name. By
        default results cover one family; set `max_families` (up to 5) to merge
        listings from multiple families in one call.

        Sizes typed in `query` (such as "M3 socket head cap screw") are applied
        automatically using McMaster's primary match, and reported in
        `applied_query_specs`. Use `filters` to override or narrow further.

        Args:
            query: The kind of part (e.g. "M3 socket head cap screw") or a part number.
            family: Part of a family's title, to pick which family to list.
            filters: Spec column to value, such as {"Thread Size": "M3", "Lg.": "10 mm"}.
                Use get_filters for the exact columns and values.
            sort: "price", "price-desc", "part" or a spec column name.
            limit: How many listings to return, 1 to 200.
            offset: How many listings to skip, for paging.
            max_families: How many organizing families to combine when `family` is
                omitted, 1 to 5.
        """
        query = _check_query(query)
        if not 1 <= limit <= MAX_LIMIT:
            raise ToolError(f"limit must be from 1 to {MAX_LIMIT}")
        if offset < 0:
            raise ToolError("offset must not be negative")
        if not 1 <= max_families <= MAX_SEARCH_FAMILIES:
            raise ToolError(f"max_families must be from 1 to {MAX_SEARCH_FAMILIES}")
        try:
            results, part, applied_specs, ambiguous_specs = _run(
                catalog,
                lambda c: c.search_enhanced(
                    query,
                    family=family,
                    filters=filters,
                    sort=sort,
                    limit=limit,
                    offset=offset,
                    max_families=max_families,
                ),
            )
        except NoResults as exc:
            return {"total": 0, "listings": [], "note": str(exc)}

        if part is not None:
            return {"search_type": "part", "part": _format_part(part)}

        assert results is not None
        out: Dict[str, Any] = {
            "total": results.total,
            "product_family": results.product_family,
            "url": results.url,
            "listings": [
                _listing(item, include_family=max_families > 1) for item in results.listings
            ],
            "families": _families(results.families),
            "families_total": len(results.families),
        }
        if applied_specs:
            out["applied_query_specs"] = applied_specs
        if ambiguous_specs:
            out["ambiguous_specs"] = ambiguous_specs
        return out

    @server.tool(annotations=read_only)
    def get_part(part_number: str) -> Dict[str, Any]:
        """Look up full details for a single McMaster-Carr part number.

        Returns title, description, full specs (including specs not shown in
        search tables), product images, 2D dimensional diagram GIFs, available
        2D/3D CAD formats and URLs, datasheets (when published), discontinued
        status, and — when McMaster serves them — quantity price breaks and
        stock/delivery estimates.

        Product image and 2D diagram GIF URLs can be downloaded directly with
        curl. McMaster may return HTTP 403 on live pricing/stock endpoints or
        direct CAD downloads for automated clients; any unavailable sections are
        listed in `unavailable`.

        Args:
            part_number: McMaster-Carr part number, such as "91290A115".
        """
        part_number = _check_part_number(part_number)
        part = _run(catalog, lambda c: c.lookup_part(part_number))
        return _format_part(part)

    @server.tool(annotations=read_only)
    def get_filters(
        query: str,
        family: Optional[str] = None,
        column: Optional[str] = None,
        contains: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List the spec columns and values that can narrow a McMaster-Carr search.

        Pass them to search as `filters`. An empty result means the query has no
        product table to filter: search it first and pick a family.

        Args:
            query: The same query as for search.
            family: The same family as for search.
            column: Optional column name prefix/filter to return only matching columns.
            contains: Optional substring to filter the returned values within each column.
        """
        query = _check_query(query)
        try:
            facets = _run(catalog, lambda c: c.facets(query, family=family))
        except NoResults:
            facets = {}

        col_needle = (column or "").strip().lower()
        val_needle = (contains or "").strip().lower()
        filtered: Dict[str, Dict[str, Any]] = {}
        for col_name, values in facets.items():
            if col_needle and col_needle not in col_name.lower():
                continue
            matched_values = (
                [v for v in values if val_needle in v.lower()] if val_needle else values
            )
            if val_needle and not matched_values:
                continue
            filtered[col_name] = {
                "values": [_cut(v) for v in matched_values[:MAX_FILTER_VALUES]],
                "total": len(matched_values),
            }
        return {"filters": filtered}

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
