# mcmaster changelog

## 0.2.0

- Add `get_part` for single-part lookups (full specs, description, product images, 2D dimensional diagram GIFs, available 2D/3D CAD formats and URLs, datasheets when published, discontinued status, and quantity price breaks / stock when McMaster serves them), with graceful partial degradation on HTTP 403.
- Return full part details when `search` is given a part number.
- Apply McMaster's primary `IISpecsAmbiguous` spec reading so sizes typed in `query` (such as `M3 socket head cap screw`) are not ignored, and report `applied_query_specs` / `ambiguous_specs`.
- Rename opaque fallback table columns (`group_1` -> `Product Group`, `pack` -> `Pack Option`).
- Add `max_families` (up to 5) to `search` to merge listings across multiple organizing families in one call.
- Raise result caps (`limit` up to 200, up to 100 families with `families_total`, up to 200 filter values) and add `column` / `contains` filtering to `get_filters`.
- URL-encode `search_name` in `Referer` headers so trademarked brand names (such as `Loctite®`) do not crash `httpx`.

## 0.1.1

- Fix a `filters` value with a unit (such as `10 mm`) matching nothing once the table was narrowed.
- Fix a size also matching its decimal sizes (`M3` matching `M3.5`).
- Tell the model to put sizes in `filters` rather than in the query.

## 0.1.0

First release: `search` and `get_filters`, over frk2/mcmaster-cli.
