"""Run inside the image by smoke-test.sh. Nothing here reaches McMaster."""

import unittest

import anyio
from mcmaster import McMaster
from mcmaster.errors import AuthenticationError, NoResults
from mcmaster.models import Family, Listing, SearchResults
from mcp.server.mcpserver.exceptions import ToolError
from playwright.sync_api import sync_playwright

import server


class FakeClient:
    def __init__(self, search=None, facets=None):
        self._search, self._facets, self.closed = search, facets, False

    def search(self, query, **kwargs):
        return self._search(query, **kwargs)

    def facets(self, query, **kwargs):
        return self._facets(query, **kwargs)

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


class SearchTests(unittest.TestCase):
    def test_listings_carry_part_number_price_and_specs(self):
        listing = Listing(part_number="1A2", price=3.5, package_quantity=100, url="u", specs={"Lg.": "4 mm", "x": ""})
        results = SearchResults(total=1, listings=[listing], families=[Family(title="Screws", product_count=9)])
        out = call(FakeClient(search=lambda *_, **__: results), "search", {"query": "screw"})
        self.assertEqual(
            out["listings"],
            [{"part_number": "1A2", "url": "u", "price_usd": 3.5, "package_quantity": 100, "specs": {"Lg.": "4 mm"}}],
        )
        self.assertEqual(out["families"], [{"title": "Screws", "product_count": 9}])

    def test_part_number_query_points_at_the_product_page(self):
        client = FakeClient(search=raises(server.PartLookup("91290A115")))
        out = call(client, "search", {"query": "91290A115"})
        self.assertEqual(out["url"], "https://www.mcmaster.com/91290A115/")
        self.assertEqual(out["listings"], [])

    def test_per_part_requests_are_never_made(self):
        with self.assertRaises(server.PartLookup):
            server.SearchOnlyMcMaster.item(McMaster.__new__(server.SearchOnlyMcMaster), "1A2")

    def test_no_results_is_empty_not_an_error(self):
        out = call(FakeClient(search=raises(NoResults("zz"))), "search", {"query": "zz"})
        self.assertEqual(out["total"], 0)

    def test_bad_input_is_refused_before_any_request(self):
        client = FakeClient(search=raises(AssertionError("requested")))
        for arguments in ({"query": " "}, {"query": "a", "limit": 51}, {"query": "a", "offset": -1}):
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

    def test_filter_values_are_bounded_and_counted(self):
        client = FakeClient(facets=lambda *_, **__: {"Lg.": [str(i) for i in range(100)]})
        out = call(client, "get_filters", {"query": "screw"})
        self.assertEqual(len(out["filters"]["Lg."]["values"]), server.MAX_FILTER_VALUES)
        self.assertEqual(out["filters"]["Lg."]["total"], 100)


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
