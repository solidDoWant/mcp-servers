"""Run inside the image by smoke-test.sh. Nothing here reaches McMaster."""

import json
import unittest

import anyio
from mcmaster import _parse as parse_mod
from mcmaster.errors import AuthenticationError, NoResults
from mcmaster.models import CadFile, Family, Image, Item, Listing, PriceBreak, SearchResults, SpecGroup
from mcp.server.mcpserver.exceptions import ToolError
from playwright.sync_api import sync_playwright

import server


class FakeClient:
    def __init__(self, search=None, facets=None, lookup=None):
        self._search = search
        self._facets = facets
        self._lookup = lookup
        self.closed = False

    def search_enhanced(self, query, **kwargs):
        return self._search(query, **kwargs)

    def facets(self, query, **kwargs):
        return self._facets(query, **kwargs)

    def lookup_part(self, part_number):
        return self._lookup(part_number)

    def close(self):
        self.closed = True


def call(client, name, arguments, catalog=None):
    mcp = server.build_server(catalog or server.Catalog(lambda: client))

    async def run():
        return await mcp._tool_manager.call_tool(name, arguments, context=None)

    return anyio.run(run)


def raises(exc):
    def fn(*_, **__):
        raise exc

    return fn


def sample_item_payload():
    return json.dumps(
        {
            "PartNbrTxt": "91290A115",
            "TitleTxt": "Black-Oxide Alloy Steel Socket Head Screw, M3 x 0.5 mm, 10 mm Long",
            "ReactData": {
                "Headers": {"Primary": "Socket Head Screw", "Secondary": "M3 x 0.5 mm, 10 mm Long"},
                "Copies": ["Made of alloy steel."],
                "Breadcrumbs": [{"Name": "Screws"}, {"Name": "91290A115"}],
                "TableEntries": [
                    {"Type": "TableEntrySpec", "Name": "Thread Size", "Value": "M3 × 0.5 mm", "IsIndented": False},
                    {"Type": "TableEntrySpec", "Name": "RoHS Compliance", "Value": "RoHS 3 Compliant", "IsIndented": False},
                ],
                "SafetySheetUrl": "/mvC/Library/SDS/91290A115_SDS.pdf",
            },
            "ImageLayoutComponentDat": {
                "ImageDataList": [
                    {
                        "ImageSrcLarge": "/mvC/Contents/gfx/ImageCache/912/91290A115@4x.png",
                        "ImageSrcSmall": "/mvC/Contents/gfx/ImageCache/912/91290A115@2x.png",
                        "ThumbnailSrc": "/mvC/Contents/gfx/ImageCache/912/91290A115@100p.png",
                        "ImageAltTxt": "Front view",
                    }
                ],
                "CADImageCarouselData": {
                    "ThumbnailSrc": "/mvC/Library/CAD2/20260302/91290A115S.GIF",
                    "CADImageDataList": [
                        {
                            "ImageSrcLarge": "/mvC/Library/CAD2/20260302/91290A115X.GIF",
                            "ImageSrcSmall": "/mvC/Library/CAD2/20260302/91290A115S.GIF",
                            "ImageAltTxt": "2D dimensional drawing",
                        }
                    ],
                },
            },
            "CadDownloadInfo": {
                "AvailableCAD": {
                    "TwoDDownloads": [
                        {"DisplayName": "2-D DXF", "FilePath": "/mvC/Library/CAD2/91290A115.DXF", "IsSimplified": False},
                        {"DisplayName": "2-D PDF", "FilePath": "/mvC/Library/CAD2/91290A115.PDF", "IsSimplified": False},
                    ],
                    "ThreeDDownloads": [
                        {"DisplayName": "3-D STEP", "FilePath": "/mvC/Library/CAD2/91290A115.STEP", "IsSimplified": False},
                        {"DisplayName": "3-D Solidworks", "FilePath": "/mvC/Library/CAD2/91290A115.SLDPRT", "IsSimplified": False},
                    ],
                }
            },
        }
    )


class SearchTests(unittest.TestCase):
    def test_listings_carry_part_number_price_and_specs(self):
        listing = Listing(part_number="1A2", price=3.5, package_quantity=100, url="u", specs={"Lg.": "4 mm", "x": ""})
        results = SearchResults(total=1, listings=[listing], families=[Family(title="Screws", product_count=9)])
        out = call(FakeClient(search=lambda *_, **__: (results, None, [], [])), "search", {"query": "screw"})
        self.assertEqual(
            out["listings"],
            [{"part_number": "1A2", "url": "u", "price_usd": 3.5, "package_quantity": 100, "specs": {"Lg.": "4 mm"}}],
        )
        self.assertEqual(out["families"], [{"title": "Screws", "product_count": 9}])
        self.assertEqual(out["families_total"], 1)

    def test_part_number_query_returns_part_details(self):
        part = server.PartLookupResult(
            part_number="91290A115",
            url="https://www.mcmaster.com/91290A115/",
            item=Item(
                part_number="91290A115",
                title="Socket Head Screw",
                url="https://www.mcmaster.com/91290A115/",
                specs={"Thread Size": "M3"},
                cad_files=[CadFile(name="3-D STEP", dimension="3-D", extension="STEP", url="https://www.mcmaster.com/x.STEP")],
            ),
        )
        client = FakeClient(search=lambda *_, **__: (None, part, [], []))
        out = call(client, "search", {"query": "91290A115"})
        self.assertEqual(out["search_type"], "part")
        self.assertEqual(out["part"]["part_number"], "91290A115")
        self.assertEqual(out["part"]["cad_formats"], ["3-D STEP"])

    def test_applied_query_specs_and_ambiguous_specs_are_reported(self):
        results = SearchResults(total=1, listings=[], families=[])
        applied = [{"attribute": "thread size", "value": "m3"}]
        ambiguous = [[{"attribute": "thread size", "value": "m3"}, {"attribute": "drive size", "value": "3 mm"}]]
        client = FakeClient(search=lambda *_, **__: (results, None, applied, ambiguous))
        out = call(client, "search", {"query": "M3 socket head cap screw"})
        self.assertEqual(out["applied_query_specs"], applied)
        self.assertEqual(out["ambiguous_specs"], ambiguous)

    def test_multi_family_search_includes_product_family_on_listings(self):
        listings = [
            Listing(part_number="1A", url="u1", product_family="Alloy Steel", specs={"Lg.": "10 mm"}),
            Listing(part_number="2B", url="u2", product_family="Stainless Steel", specs={"Lg.": "10 mm"}),
        ]
        results = SearchResults(total=2, listings=listings, product_family="Alloy Steel, Stainless Steel")
        client = FakeClient(search=lambda *_, **__: (results, None, [], []))
        out = call(client, "search", {"query": "screw", "max_families": 2})
        self.assertEqual([l["product_family"] for l in out["listings"]], ["Alloy Steel", "Stainless Steel"])

    def test_no_results_is_empty_not_an_error(self):
        out = call(FakeClient(search=raises(NoResults("zz"))), "search", {"query": "zz"})
        self.assertEqual(out["total"], 0)

    def test_bad_input_is_refused_before_any_request(self):
        client = FakeClient(search=raises(AssertionError("requested")))
        for arguments in (
            {"query": " "},
            {"query": "a", "limit": server.MAX_LIMIT + 1},
            {"query": "a", "offset": -1},
            {"query": "a", "max_families": 0},
            {"query": "a", "max_families": server.MAX_SEARCH_FAMILIES + 1},
        ):
            with self.assertRaises(ToolError):
                call(client, "search", arguments)

    def test_refusal_is_an_error_and_starts_a_cooldown(self):
        made = []

        def factory():
            made.append(FakeClient(search=raises(AuthenticationError("403"))))
            return made[-1]

        catalog = server.Catalog(factory, clock=lambda: 0.0)
        for _ in range(2):
            with self.assertRaises(ToolError):
                call(None, "search", {"query": "a"}, catalog)
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0].closed)

    def test_filter_values_are_bounded_and_filterable(self):
        client = FakeClient(
            facets=lambda *_, **__: {
                "Thread Size": ["M2", "M3 × 0.5 mm", "M4 × 0.7 mm"],
                "Lg.": [f"{i} mm" for i in range(300)],
            }
        )
        out = call(client, "get_filters", {"query": "screw"})
        self.assertEqual(len(out["filters"]["Lg."]["values"]), server.MAX_FILTER_VALUES)
        self.assertEqual(out["filters"]["Lg."]["total"], 300)

        narrowed = call(client, "get_filters", {"query": "screw", "column": "thread", "contains": "m3"})
        self.assertEqual(list(narrowed["filters"].keys()), ["Thread Size"])
        self.assertEqual(narrowed["filters"]["Thread Size"]["values"], ["M3 × 0.5 mm"])


class PartLookupTests(unittest.TestCase):
    def test_full_part_capture_parses_specs_cad_diagrams_documents_pricing_and_stock(self):
        capture = server.PartPageCapture(
            item_status=200,
            item_text=sample_item_payload(),
            dynamic_status=200,
            dynamic_text=json.dumps(
                {
                    "PrceTxt": "$13.23 per pack of 100",
                    "PrceTiers": [
                        {"PrceTierQtyTxt": "1-4 Packs", "PrceTierPrceTxt": "$13.23", "PrceLvl": 1},
                        {"PrceTierQtyTxt": "5+ Packs", "PrceTierPrceTxt": "$11.90", "PrceLvl": 2},
                    ],
                    "IsDiscontinued": False,
                }
            ),
            stock_status=200,
            stock_text=json.dumps({"StkMsgTxt": "In stock, ships today"}),
        )
        parsed = server.parse_part_capture("91290A115", capture)
        out = call(FakeClient(lookup=lambda _: parsed), "get_part", {"part_number": "91290A115"})

        self.assertEqual(out["part_number"], "91290A115")
        self.assertEqual(out["price_usd"], 13.23)
        self.assertEqual(len(out["price_breaks"]), 2)
        self.assertEqual(out["stock"], "In stock, ships today")
        self.assertEqual(out["specs"]["RoHS Compliance"], "RoHS 3 Compliant")
        self.assertEqual(len(out["images"]), 1)
        self.assertEqual(len(out["diagrams_2d"]), 1)
        self.assertTrue(out["diagrams_2d"][0]["url"].endswith("91290A115X.GIF"))
        self.assertEqual(out["cad_formats"], ["2-D DXF", "2-D PDF", "3-D STEP", "3-D Solidworks"])
        self.assertEqual(out["documents"], [{"kind": "sds", "url": "https://www.mcmaster.com/mvC/Library/SDS/91290A115_SDS.pdf"}])
        self.assertNotIn("unavailable", out)

    def test_partial_403_returns_available_data_and_marks_unavailable_sections(self):
        capture = server.PartPageCapture(
            item_status=200,
            item_text=sample_item_payload(),
            dynamic_status=403,
            stock_status=403,
        )
        parsed = server.parse_part_capture("91290A115", capture, discontinued_hint=True)
        out = call(FakeClient(lookup=lambda _: parsed), "get_part", {"part_number": "91290A115"})

        self.assertTrue(out["discontinued"])
        self.assertEqual(out["cad_formats"], ["2-D DXF", "2-D PDF", "3-D STEP", "3-D Solidworks"])
        self.assertEqual(out["unavailable"], ["pricing_and_price_breaks", "stock_and_delivery"])
        self.assertIn("403", out["note"])

    def test_full_403_falls_back_cleanly_without_raising(self):
        capture = server.PartPageCapture(item_status=403, dynamic_status=403, stock_status=403)
        parsed = server.parse_part_capture("91290A115", capture, discontinued_hint=False)
        out = call(FakeClient(lookup=lambda _: parsed), "get_part", {"part_number": "91290A115"})

        self.assertEqual(out["url"], "https://www.mcmaster.com/91290A115/")
        self.assertEqual(out["unavailable"], ["part_details", "pricing_and_price_breaks", "stock_and_delivery"])

    def test_invalid_part_number_is_rejected_before_any_request(self):
        client = FakeClient(lookup=raises(AssertionError("requested")))
        for bad in ("", "   ", "../etc/passwd", "91290 A115"):
            with self.assertRaises(ToolError):
                call(client, "get_part", {"part_number": bad})


class QuerySpecAndColumnTests(unittest.TestCase):
    def test_ambiguous_query_specs_apply_primary_reading_unless_filtered(self):
        answer = parse_mod.SearchAnswer(
            kind="term",
            result_id=123,
            name="socket head cap screws",
            ambiguous_specs=[
                [
                    {"attribute": "thread size", "value": "m3", "value_id": 111},
                    {"attribute": "drive size", "value": "3 mm", "value_id": 222},
                ]
            ],
        )
        entities, applied, ambiguous = server._select_query_specs(answer, None)
        self.assertEqual(entities, ["111"])
        self.assertEqual(applied, [{"attribute": "thread size", "value": "m3"}])
        self.assertEqual(len(ambiguous[0]), 2)

        entities_override, applied_override, _ = server._select_query_specs(answer, {"Thread Size": "M4"})
        self.assertEqual(entities_override, [])
        self.assertEqual(applied_override, [])

    def test_unhelpful_fallback_column_names_are_renamed(self):
        table = {
            "ColumnIds": ["1", "2", "3"],
            "Transformations": {
                "StackPivoting": {"OrderedStackPivotLevels": [{"ColumnId": "1"}]},
                "HorizontalPivoting": {"GroupingColumnId": "2"},
            },
            "Metadata": {
                "ColumnIdToMetadata": {
                    "1": {"Type": "Attribute", "Name": {"Components": [{"Text": "GS 1 - Base "}]}},
                    "2": {"Type": "Attribute", "Name": {"Components": [{"Text": "GH - Default"}]}},
                    "3": {"Type": "Attribute", "Name": {"Components": [{"Text": "Thread Size"}]}},
                }
            },
        }
        cols = parse_mod.build_columns(table)
        self.assertEqual([c.name for c in cols], ["Product Group", "Pack Option", "Thread Size"])


class FilterTests(unittest.TestCase):
    def test_a_size_does_not_match_a_decimal_size(self):
        self.assertTrue(server.library._value_matches("M3 × 0.5 mm", "M3"))
        self.assertFalse(server.library._value_matches("M3.5 × 0.6 mm", "M3"))
        self.assertFalse(server.library._value_matches("2.5 mm", "5 mm"))

    def test_a_filter_with_a_unit_matches_a_column_that_carries_it(self):
        row = Listing(specs={"Lg., mm": "10"})
        self.assertTrue(server.library._matches(row, {"Lg.": "10 mm"}))
        self.assertTrue(server.library._matches(row, {"Lg.": "10"}))
        self.assertFalse(server.library._matches(row, {"Lg.": "12 mm"}))
        self.assertFalse(server.library._matches(row, {"Material": "steel"}))


class BrowserTests(unittest.TestCase):
    def test_chromium_starts_as_the_cluster_runs_it(self):
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content("<p>ok</p>")
            self.assertEqual(page.inner_text("p"), "ok")
            browser.close()


if __name__ == "__main__":
    unittest.main()
